import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from services import user_store


class StreakEvaluationTest(unittest.TestCase):
    def test_only_first_evaluation_counts_toward_streak_and_recovery(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        today = date.today().isoformat()
        feedback = {
            "score": 8,
            "verdict": "Good answer",
            "strengths": [],
            "weaknesses": [],
            "missing_points": [],
            "ideal_answer": "Example answer",
            "follow_up_questions": [],
        }
        app_path = Path(__file__).resolve().parents[1] / "app.py"

        for streak, frozen in ((3, 0), (0, 3)):
            with self.subTest(streak=streak, frozen=frozen), TemporaryDirectory() as data_dir:
                project_dir = Path(data_dir)
                with (
                    patch.object(user_store, "_DATA_DIR", project_dir / "data"),
                    patch.object(user_store, "get_client", return_value=None),
                    patch("services.gemini_client.evaluate_answer", return_value=feedback),
                ):
                    user_id = "streak-test-user"
                    user_store.save_user_stats(user_id, {
                        **user_store.DEFAULT_STATS,
                        "streak": streak,
                        "frozen_streak": frozen,
                        "last_activity_date": yesterday,
                    })
                    user_store.save_answer(user_id, "Python", 0, "Saved answer", feedback)
                    app = AppTest.from_file(str(app_path))
                    app.session_state["user"] = {"id": user_id, "username": "tester"}
                    app.run()
                    self.assertEqual(app.text_area[0].value, "Saved answer")
                    user_dir = project_dir / "users" / user_id
                    self.assertTrue((user_dir / "stats.json").is_file())
                    self.assertTrue((user_dir / "answers_cache.json").is_file())

                    self._click(app, "Оцінити відповідь")
                    saved = user_store.load_user_stats(user_id)
                    self.assertEqual(saved["last_activity_date"], yesterday)
                    self.assertEqual(saved["streak"], streak)
                    self.assertEqual(saved["recovery_progress"], 0)

                    self._click(app, "Наступне")
                    app.text_area[0].set_value("First answer")
                    self._click(app, "Оцінити відповідь")
                    saved = user_store.load_user_stats(user_id)
                    self.assertEqual(saved["last_activity_date"], today)
                    self.assertEqual(saved["streak"], 0 if frozen else 4)
                    self.assertEqual(saved["recovery_progress"], 1 if frozen else 0)

    def _click(self, app, label):
        next(button for button in app.button if button.label == label).click().run()
        self.assertFalse(app.exception)
