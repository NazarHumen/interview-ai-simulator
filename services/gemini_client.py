import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Annotated

from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, Field
from pydantic_core import from_json

load_dotenv()

logger = logging.getLogger(__name__)

_PROMPTS_DIR = Path(__file__).parent.parent / "prompts"

_PRIMARY_MODEL = "gemini-3.8-flash"

_AUDIO_MODELS = (
    _PRIMARY_MODEL,
    "gemini-4-hydrogen",
)

_MODELS = (
    *_AUDIO_MODELS,
    "gemma-4-26b-a4b-it",
    "gemma-4-31b-it",
)

_FLASH_THINKING = types.ThinkingConfig(
    thinking_level=types.ThinkingLevel.LOW
)


def _read_prompt(filename: str) -> str:
    return (_PROMPTS_DIR / filename).read_text(encoding="utf-8")


def _get_client(api_key: str | None = None) -> genai.Client:
    api_key = (api_key or os.getenv("GEMINI_API_KEY") or "").strip()

    if not api_key:
        raise ValueError(
            "GEMINI_API_KEY is not set. Check your API key."
        )

    return genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            api_version="v1beta"
        ),
    )


class _Evaluation(BaseModel):
    score: (
            Annotated[int, Field(ge=1, le=10)]
            | Annotated[float, Field(ge=1, le=10)]
    )
    verdict: str
    strengths: list[str]
    weaknesses: list[str]
    missing_points: list[str]
    ideal_answer: str
    follow_up_questions: list[str]


def _log_error(model: str, error: Exception) -> str:
    code = getattr(error, "code", None)
    status = getattr(error, "status", None)

    description = str(code or type(error).__name__)

    if status:
        description += f" {status}"

    logger.warning(
        "Model %s failed: %s",
        model,
        description,
    )

    return f"{model}: {description}"


def _generate(
        contents: str | list[types.Part],
        temperature: float = 1.0,
        *,
        models: tuple[str, ...] = _MODELS,
        api_key: str | None = None,
) -> str:
    client = _get_client(api_key)

    configs = {
        _PRIMARY_MODEL: types.GenerateContentConfig(
            thinking_config=_FLASH_THINKING,
        ),
        "gemini-4-hydrogen": None,
    }

    gemma_config = types.GenerateContentConfig(
        temperature=temperature,
    )

    errors: list[str] = []
    last_error: Exception | None = None

    for model in models:
        try:
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=configs.get(model, gemma_config),
            )

            text = (response.text or "").strip()

            if not text:
                raise ValueError("Model returned an empty response.")

            logger.info("Model %s responded successfully", model)

            return text

        except Exception as error:
            last_error = error
            errors.append(_log_error(model, error))

    raise RuntimeError(
        "Не вдалося отримати відповідь від жодної моделі:\n"
        + "\n".join(errors)
    ) from last_error


def generate_question(
        topic: str,
        difficulty: str,
        *,
        api_key: str | None = None,
) -> str:
    """Generate one interview question."""

    template = _read_prompt("question_prompt.txt")

    prompt = template.format(
        topic=topic,
        difficulty=difficulty,
    )

    return _generate(
        prompt,
        temperature=1.5,
        api_key=api_key,
    )


def transcribe_answer(
        audio: bytes,
        *,
        api_key: str | None = None,
) -> str:
    """Transcribe a WAV recording without grading or translating."""

    if not audio:
        raise ValueError(
            "Запис порожній. Запишіть відповідь ще раз."
        )

    if len(audio) > 10_000_000:
        raise ValueError(
            "Розмір запису перевищує 10 МБ. "
            "Запишіть коротшу відповідь."
        )

    unclear = "[нерозбірливо]"

    prompt = (
        "Дослівно розшифруй мовлення в аудіозаписі. "
        "Збережи мову оригіналу та англійські технічні терміни. "
        "Повертай лише текст розшифрування. "
        "Не перекладай, не доповнюй та не оцінюй відповідь. "
        f"Нерозбірливі фрагменти позначай як {unclear}. "
        "Якщо немає жодного розбірливого слова, "
        f"поверни лише {unclear}."
    )

    transcript = _generate(
        [
            types.Part.from_text(text=prompt),
            types.Part.from_bytes(
                data=audio,
                mime_type="audio/wav",
            ),
        ],
        models=_AUDIO_MODELS,
        api_key=api_key,
    )

    if not transcript or transcript == unclear:
        raise ValueError(
            "У записі не чути розбірливого мовлення. "
            "Спробуйте ще раз."
        )

    return transcript


def evaluate_answer(
        question: str,
        answer: str,
        *,
        on_update: Callable[[dict], None] | None = None,
        api_key: str | None = None,
) -> dict:
    """Stream partial feedback and return a validated evaluation."""

    template = _read_prompt("evaluation_prompt.txt")

    prompt = template.format(
        question=question,
        answer=answer,
    )

    client = _get_client(api_key)
    schema = _Evaluation.model_json_schema()

    errors: list[str] = []
    last_error: Exception | None = None

    for model in _MODELS:
        config = types.GenerateContentConfig(
            thinking_config=(
                _FLASH_THINKING
                if model == _PRIMARY_MODEL
                else None
            ),
            response_mime_type=(
                "application/json"
                if model in _AUDIO_MODELS
                else None
            ),
            response_json_schema=(
                schema
                if model in _AUDIO_MODELS
                else None
            ),
        )

        raw = ""
        cleaned = ""
        preview = {}

        try:
            stream = client.models.generate_content_stream(
                model=model,
                contents=prompt,
                config=config,
            )

            for chunk in stream:
                text = chunk.text

                if not text:
                    continue

                raw += text

                cleaned = re.sub(
                    r"^```(?:json)?\s*|\s*```$",
                    "",
                    raw.strip(),
                )

                if on_update is not None:
                    try:
                        partial = from_json(
                            cleaned,
                            allow_partial="trailing-strings",
                        )
                    except ValueError:
                        continue

                    if isinstance(partial, dict) and partial != preview:
                        on_update(partial)
                        preview = partial

            evaluation = _Evaluation.model_validate_json(
                cleaned,
                strict=True,
            ).model_dump()

            logger.info(
                "Evaluation completed successfully using %s",
                model,
            )

            return evaluation

        except Exception as error:
            last_error = error
            errors.append(_log_error(model, error))

            if preview and on_update is not None:
                on_update({})

    raise RuntimeError(
        "Не вдалося оцінити відповідь:\n"
        + "\n".join(errors)
    ) from last_error
