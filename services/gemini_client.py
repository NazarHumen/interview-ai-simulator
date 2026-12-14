import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, Field, ValidationError
from pydantic_core import from_json

load_dotenv()

_PROMPTS_DIR = Path(__file__).parent.parent / "prompts"


def _read_prompt(filename: str) -> str:
    return (_PROMPTS_DIR / filename).read_text(encoding="utf-8")


def _get_client() -> genai.Client:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise ValueError("GEMINI_API_KEY is not set. Check your .env file.")
    return genai.Client(api_key=api_key)


_PRIMARY_MODEL = "gemini-3.8-flash"
_AUDIO_MODELS = (_PRIMARY_MODEL, "gemini-4-hydrogen")
_MODELS = (*_AUDIO_MODELS, "gemma-4-31b-it", "gemma-4-12b")
_FLASH_THINKING = types.ThinkingConfig(thinking_level=types.ThinkingLevel.LOW)


class _Evaluation(BaseModel):
    score: Annotated[int, Field(ge=1, le=10)] | Annotated[float, Field(ge=1, le=10)]
    verdict: str
    strengths: list[str]
    weaknesses: list[str]
    missing_points: list[str]
    ideal_answer: str
    follow_up_questions: list[str]


def _generate(
        contents: str | list[types.Part],
        temperature: float = 1.0,
        *,
        models: tuple[str, ...] = _MODELS,
) -> str:
    client = _get_client()
    configs = {
        _PRIMARY_MODEL: types.GenerateContentConfig(thinking_config=_FLASH_THINKING),
        "gemini-4-hydrogen": None,
    }
    gemma_config = types.GenerateContentConfig(temperature=temperature)
    last_error = None
    for model in models:
        try:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=configs.get(model, gemma_config),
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
        models=_AUDIO_MODELS,
    )
    if not transcript or transcript == unclear:
        raise ValueError(
            "У записі не чути розбірливого мовлення. Спробуйте ще раз.")
    return transcript


def evaluate_answer(
        question: str,
        answer: str,
        *,
        on_update: Callable[[dict], None] | None = None,
) -> dict:
    """Publish partial feedback and return a validated evaluation when it finishes."""
    template = _read_prompt("evaluation_prompt.txt")
    prompt = template.format(question=question, answer=answer)
    client = _get_client()
    schema = _Evaluation.model_json_schema()
    last_error = None
    for model in _MODELS:
        config = types.GenerateContentConfig(
            thinking_config=_FLASH_THINKING if model == _PRIMARY_MODEL else None,
            response_mime_type="application/json" if model in _AUDIO_MODELS else None,
            response_json_schema=schema if model in _AUDIO_MODELS else None,
        )
        raw = ""
        cleaned = ""
        preview = {}
        try:
            for chunk in client.models.generate_content_stream(
                    model=model, contents=prompt, config=config):
                text = chunk.text
                if not text:
                    continue
                raw += text
                cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip())
                if on_update is not None:
                    try:
                        partial = from_json(cleaned, allow_partial="trailing-strings")
                    except ValueError:
                        continue
                    if isinstance(partial, dict) and partial != preview:
                        on_update(partial)
                        preview = partial
            return _Evaluation.model_validate_json(cleaned, strict=True).model_dump()
        except Exception as error:
            last_error = error
            if preview and on_update is not None:
                on_update({})

    if isinstance(last_error, ValidationError):
        raise ValueError(
            "Модель повернула неповну або некоректну оцінку. Спробуйте ще раз."
        ) from last_error
    raise last_error
