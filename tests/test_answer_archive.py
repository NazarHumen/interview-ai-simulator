import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from services import user_store


class AnswerArchiveTest(unittest.TestCase):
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
