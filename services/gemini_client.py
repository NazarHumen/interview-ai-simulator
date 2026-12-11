import json
import os
import re
from pathlib import Path

from dotenv import load_dotenv
from google import genai
from google.genai import types

load_dotenv()

_PROMPTS_DIR = Path(__file__).parent.parent / "prompts"


def _read_prompt(filename: str) -> str:
    return (_PROMPTS_DIR / filename).read_text(encoding="utf-8")


def _get_client() -> genai.Client:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not set. Check your .env file.")
    return genai.Client(api_key=api_key)


_PRIMARY_MODEL = "gemini-4-hydrogen"
_AUDIO_MODELS = (_PRIMARY_MODEL, "gemini-3.8-flash")
_MODELS = (*_AUDIO_MODELS, "gemma-4-31b-it", "gemma-4-12b")


def _generate(
        contents: str | list[types.Part],
        temperature: float = 1.0,
        *,
        models: tuple[str, ...] = _MODELS,
) -> str:
    client = _get_client()
    fallback_config = types.GenerateContentConfig(temperature=temperature)
    last_error = None
    for model in models:
        try:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=None if model == _PRIMARY_MODEL else fallback_config,
            )
            return response.text.strip()
        except Exception as e:
            last_error = e
            continue
    raise last_error


def generate_question(topic: str, difficulty: str) -> str:
    """Generate one interview question for the given topic and difficulty."""
    template = _read_prompt("question_prompt.txt")
    prompt = template.format(topic=topic, difficulty=difficulty)
    return _generate(prompt, temperature=1.5)


def transcribe_answer(audio: bytes) -> str:
    """Transcribe a WAV recording without grading or translating the answer."""
    if not audio:
        raise ValueError("Запис порожній. Запишіть відповідь ще раз.")
    if len(audio) > 10_000_000:
        raise ValueError(
            "Розмір запису перевищує 10 МБ. Запишіть коротшу відповідь.")

    unclear = "[нерозбірливо]"
    prompt = (
        "Дослівно розшифруй мовлення в аудіозаписі. Збережи мову оригіналу "
        "та англійські технічні терміни. Повертай лише текст розшифрування. "
        "Не перекладай, не доповнюй та не оцінюй відповідь. "
        f"Нерозбірливі фрагменти позначай як {unclear}. Якщо немає жодного "
        f"розбірливого слова, поверни лише {unclear}."
    )
    transcript = _generate(
        [
            types.Part.from_text(text=prompt),
            types.Part.from_bytes(data=audio, mime_type="audio/wav"),
        ],
        temperature=0.0,
        models=_AUDIO_MODELS,
    )
    if not transcript or transcript == unclear:
        raise ValueError(
            "У записі не чути розбірливого мовлення. Спробуйте ще раз.")
    return transcript


def evaluate_answer(question: str, answer: str) -> dict:
    """Send question + answer to Gemini and return parsed evaluation JSON."""
    template = _read_prompt("evaluation_prompt.txt")
    prompt = template.format(question=question, answer=answer)
    raw = _generate(prompt)

    # Strip markdown code fences if model wraps response anyway
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(),
                     flags=re.MULTILINE)

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as e:
        raise ValueError(
            f"Gemini returned malformed JSON: {e}\n\nRaw response:\n{raw}")
