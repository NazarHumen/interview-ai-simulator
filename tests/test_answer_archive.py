import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from services import user_store


class AnswerArchiveTest(unittest.TestCase):
    def test_remote_evaluations_sync_to_the_same_local_file(self):
        app_path = Path(__file__).resolve().parents[1] / "app.py"
        user_id = "answer-test-user"
        feedback = {"score": 8, "verdict": "Добре"}
        updated_feedback = {"score": 9, "verdict": "Точніше"}
        client = Mock()
        answers = Mock()
        other_table = Mock()
        other_table.select.return_value.eq.return_value.execute.return_value.data = []
        other_table.select.return_value.eq.return_value.limit.return_value.execute.return_value.data = []
        client.table.side_effect = lambda name: answers if name == "user_answers" else other_table
        query = answers.select.return_value.eq
        query.return_value.execute.return_value.data = []

        with (
            TemporaryDirectory() as temp_dir,
            patch.object(user_store, "_DATA_DIR", Path(temp_dir) / "data"),
            patch.object(user_store, "get_client", return_value=client),
            patch.object(user_store, "archive_answer", side_effect=OSError("Read-only disk")),
            patch("services.gemini_client.evaluate_answer",
                  side_effect=[feedback, ValueError("Gemini unavailable"), updated_feedback]),
        ):
            app = AppTest.from_file(str(app_path))
            app.session_state["user"] = {"id": user_id, "username": "tester"}
            app.run()
            question = app.session_state["question"]
            app.text_area[0].set_value("Оцінена відповідь")
            self._submit(app)
            self.assertFalse(app.error)
            self.assertTrue(app.warning)
            self.assertFalse(app.get("download_button"))

            saved_row = answers.upsert.call_args.args[0]
            query.return_value.execute.return_value.data = [saved_row]
            directory = Path(temp_dir) / "answers"
            path = directory / "Python" / user_id / "Python-інтерпретована-чи-компільована-мова-1.json"
            self.assertFalse(path.exists())
            self.assertEqual(user_store.sync_answer_archive(client, user_id, {}), 1)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["answer"], "Оцінена відповідь")

            app.text_area[0].set_value("Відредагована чернетка")
            next(button for button in app.button if button.label == "Наступне").click().run()
            answers.upsert.assert_called_once()
            next(button for button in app.button
                 if button.label == "Розпочати / Продовжити").click().run()
            self.assertEqual(app.text_area[0].value, "Відредагована чернетка")

            self._submit(app)
            self.assertEqual(app.error[0].value, "Gemini unavailable")
            answers.upsert.assert_called_once()
            self.assertEqual(saved_row["answer"], "Оцінена відповідь")
            self.assertEqual(saved_row["evaluation"]["score"], 8)

            self._submit(app)
            self.assertFalse(app.error)
            self.assertEqual(answers.upsert.call_count, 2)
            updated_row = answers.upsert.call_args.args[0]
            self.assertEqual(answers.upsert.call_args.kwargs["on_conflict"], "user_id,topic,q_index")
            for key in ("user_id", "topic", "q_index"):
                self.assertEqual(updated_row[key], saved_row[key])
            self.assertEqual(updated_row["answer"], "Відредагована чернетка")

            query.return_value.execute.return_value.data = [
                updated_row,
                {"topic": "Python", "q_index": 1, "answer": "Чернетка", "evaluation": None},
            ]
            self.assertEqual(user_store.sync_answer_archive(client, user_id, {}), 1)
            self.assertEqual(user_store.sync_answer_archive(client, user_id, {}), 0)
            query.assert_called_with("user_id", user_id)
            self.assertEqual(list(directory.rglob("*.json")), [path])
            record = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(record["answer"], "Відредагована чернетка")
            self.assertEqual(record["evaluation"], updated_feedback)
            self.assertEqual(record["question"], question)

    def test_archive_contains_the_latest_successful_evaluation_for_the_question(self):
        app_path = Path(__file__).resolve().parents[1] / "app.py"
        user_id = "answer-test-user"
        feedback = {
            "score": 7,
            "verdict": "Добре",
            "strengths": ["Влучний приклад"],
            "weaknesses": [],
            "missing_points": [],
            "ideal_answer": "Зразок відповіді",
            "follow_up_questions": [],
        }
        updated_feedback = {**feedback, "score": 9}

        with TemporaryDirectory() as temp_dir:
            project_dir = Path(temp_dir)
            archive = project_dir / "answers"
            path = archive / "Python" / user_id / "Python-інтерпретована-чи-компільована-мова-1.json"
            with (
                patch.object(user_store, "_DATA_DIR", project_dir / "data"),
                patch.object(user_store, "get_client", return_value=None),
                patch("services.gemini_client.evaluate_answer",
                      side_effect=[ValueError("Gemini unavailable"), feedback, updated_feedback]),
            ):
                app = AppTest.from_file(str(app_path))
                app.session_state["user"] = {"id": user_id, "username": "tester"}
                app.run()
                question = app.session_state["question"]
                app.selectbox[0].set_value("OOP").run()
                self._submit(app)
                self.assertTrue(app.warning)
                self.assertFalse(archive.exists())

                app.text_area[0].set_value("Невдала спроба")
                self._submit(app)
                self.assertEqual(app.error[0].value, "Gemini unavailable")
                self.assertFalse(archive.exists())

                for answer, evaluation in (("Перша відповідь", feedback),
                                           ("Друга відповідь", updated_feedback)):
                    app.text_area[0].set_value(answer)
                    self._submit(app)
                    self.assertFalse(app.error)
                    self.assertTrue(path.is_file())
                    record = json.loads(path.read_text(encoding="utf-8"))
                    self.assertEqual(record["answer"], answer)
                    self.assertEqual(record["evaluation"], evaluation)
                    self.assertEqual(record["topic"], "Python")
                    self.assertEqual(record["question"], question)
                    self.assertEqual(record["user_id"], user_id)

                self.assertFalse((archive / "OOP").exists())
                self.assertEqual(list(archive.rglob("*.json")), [path])

    def _submit(self, app):
        next(button for button in app.button if button.label == "Оцінити відповідь").click().run()
        self.assertFalse(app.exception)
