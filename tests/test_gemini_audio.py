import unittest
from types import SimpleNamespace
from unittest.mock import patch

from services import gemini_client


class TranscribeAnswerTest(unittest.TestCase):
    def test_sends_wav_and_uses_audio_model_fallback(self):
        audio = b"example WAV data"
        requests = []

        def generate_content(*, model, contents, config):
            thinking = config.thinking_config if config is not None else None
            requests.append((model, thinking.thinking_level if thinking else None))
            if len(requests) == 1:
                raise RuntimeError("Primary model unavailable")
            audio_part = contents[1].inline_data
            self.assertEqual(audio_part.mime_type, "audio/wav")
            self.assertEqual(audio_part.data, audio)
            return SimpleNamespace(
                text="  ORM перетворює об'єкти на записи.  ")

        client = SimpleNamespace(
            models=SimpleNamespace(generate_content=generate_content))
        with patch.object(gemini_client, "_get_client", return_value=client):
            self.assertEqual(
                gemini_client.transcribe_answer(audio),
                "ORM перетворює об'єкти на записи.",
            )
        self.assertEqual(requests, [("gemini-3.8-flash", "LOW"),
                                    ("gemini-4-hydrogen", None)])

    def test_rejects_audio_without_intelligible_speech(self):
        for text in ("", "[нерозбірливо]"):
            with self.subTest(text=text):
                models = SimpleNamespace(
                    generate_content=lambda **kwargs: SimpleNamespace(
                        text=text),
                )
                client = SimpleNamespace(models=models)
                with patch.object(gemini_client, "_get_client",
                                  return_value=client):
                    with self.assertRaises(ValueError):
                        gemini_client.transcribe_answer(b"example WAV data")
