import unittest
from types import SimpleNamespace
from unittest.mock import patch

from services import gemini_client


_FEEDBACK_END = (
    '", "strengths": [], "weaknesses": [], "missing_points": [], '
    '"ideal_answer": "Приклад", "follow_up_questions": []}'
)


class EvaluateAnswerTest(unittest.TestCase):
    def test_shows_partial_verdict_before_flash_finishes(self):
        updates = []

        def generate_content_stream(*, model, contents, config):
            self.assertEqual(model, "gemini-3.8-flash")
            self.assertEqual(config.thinking_config.thinking_level, "LOW")
            self.assertEqual(config.response_mime_type, "application/json")
            yield SimpleNamespace(text=None)
            yield SimpleNamespace(text='{"score": 8, "verdict": "Правильно')
            self.assertEqual(updates[-1]["verdict"], "Правильно")
            yield SimpleNamespace(text=" і стисло" + _FEEDBACK_END)

        client = SimpleNamespace(models=SimpleNamespace(
            generate_content_stream=generate_content_stream))
        with patch.object(gemini_client, "_get_client", return_value=client):
            result = gemini_client.evaluate_answer("Питання", "Відповідь",
                                                   on_update=updates.append)

        self.assertEqual(result["verdict"], "Правильно і стисло")
        self.assertEqual(result["score"], 8)

    def test_discards_interrupted_preview_before_using_fallback(self):
        updates = []
        models = []

        def generate_content_stream(*, model, contents, config):
            models.append(model)
            if model == "gemini-3.8-flash":
                yield SimpleNamespace(text='{"score": 3, "verdict": "Чернетка')
                return
            self.assertEqual(updates[-1], {})
            yield SimpleNamespace(text='{"score": 8, "verdict": "Готово' + _FEEDBACK_END)

        client = SimpleNamespace(models=SimpleNamespace(
            generate_content_stream=generate_content_stream))
        with patch.object(gemini_client, "_get_client", return_value=client):
            result = gemini_client.evaluate_answer("Питання", "Відповідь",
                                                   on_update=updates.append)

        self.assertEqual(models, ["gemini-3.8-flash", "gemini-4-hydrogen"])
        self.assertEqual(updates[0]["verdict"], "Чернетка")
        self.assertEqual(result["verdict"], "Готово")
