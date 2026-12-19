"""Per-user storage for answers and progress.

Primary backend: Supabase (tables `user_answers`, `user_progress`).
Fallback: local JSON files (kept for offline/dev or when Supabase is down).
Per-user fallback files live in `users/<user_id>/` at the project root.

If no user_id is provided (anonymous/dev), the legacy shared files
`data/answers_cache.json` and `data/progress.json` are used — matching the
previous behavior so nothing breaks.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path, PureWindowsPath
from typing import Optional
from uuid import uuid4
from zipfile import ZIP_DEFLATED, ZipFile

from services.supabase_client import get_client

_DATA_DIR = Path(__file__).parent.parent / "data"
_LEGACY_ANSWERS = _DATA_DIR / "answers_cache.json"
_LEGACY_PROGRESS = _DATA_DIR / "progress.json"
_LEGACY_STATS = _DATA_DIR / "stats.json"


# ── Local fallback paths ──────────────────────────────────────────────────────
def _user_dir(user_id: str) -> Path:
    directory = _DATA_DIR.parent / "users" / str(user_id)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def _local_paths(user_id: Optional[str]) -> tuple[Path, Path]:
    if not user_id:
        return _LEGACY_ANSWERS, _LEGACY_PROGRESS
    try:
        base = _user_dir(user_id)
        return base / "answers_cache.json", base / "progress.json"
    except OSError:
        return _LEGACY_ANSWERS, _LEGACY_PROGRESS


def _stats_path(user_id: Optional[str]) -> Path:
    if not user_id:
        return _LEGACY_STATS
    try:
        return _user_dir(user_id) / "stats.json"
    except OSError:
        return _LEGACY_STATS


def _read_json(path: Path) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def _write_json(path: Path, data: dict) -> None:
    try:
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                        encoding="utf-8")
    except OSError:
        pass


def _cache_key(topic: str, idx: int) -> str:
    return f"{topic}::{idx}"


def _archive_location(user_id: str, topic: str, idx: int, question: dict) -> Path:
    for part in (topic, user_id):
        if PureWindowsPath(part).name != part or part in {"", ".", ".."}:
            raise ValueError("Не вдалося визначити папку для збереження відповіді.")
    words = re.findall(r"\w+", question["uk"])[:5]
    prefix = "-".join(words)[:70].rstrip("-") or "Питання"
    return Path("answers") / topic / user_id / f"{prefix}-{idx + 1}.json"


def _archive_record(user_id: str, topic: str, idx: int, question: dict,
                    answer: str, evaluation: dict) -> dict:
    snapshot = evaluation.get("_archive", {})
    return {
        "user_id": user_id,
        "topic": topic,
        "question_index": idx,
        "question": snapshot.get("question", question),
        "answer": snapshot.get("answer", answer),
        "evaluation": {key: value for key, value in evaluation.items() if key != "_archive"},
        "evaluated_at": snapshot.get("evaluated_at"),
    }


def _write_answer_json(path: Path, record: dict) -> None:
    temp_path = path.parent / f".{uuid4().hex}.tmp"
    try:
        temp_path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_path.replace(path)
    finally:
        temp_path.unlink(missing_ok=True)


def archive_answer(user_id: str, topic: str, idx: int, question: dict,
                   answer: str, evaluation: dict) -> None:
    """Write the evaluated answer to the server's local folder."""
    record = _archive_record(user_id, topic, idx, question, answer, evaluation)
    path = _DATA_DIR.parent / _archive_location(user_id, topic, idx, record["question"])
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_answer_json(path, record)


def export_answers(user_id: str, answers: dict, question_bank: dict) -> bytes:
    """Export evaluated answers as topic folders with one JSON per question."""
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for key, entry in answers.items():
            evaluation = entry.get("evaluation")
            topic, _, index = key.rpartition("::")
            if not evaluation or not index.isdecimal():
                continue
            idx = int(index)
            questions = question_bank.get(topic, [])
            question = questions[idx] if idx < len(questions) else None
            record = _archive_record(user_id, topic, idx, question, entry["answer"], evaluation)
            if not record["question"]:
                continue
            try:
                path = _archive_location(user_id, topic, idx, record["question"])
            except ValueError:
                continue
            archive.writestr(path.as_posix(), json.dumps(record, ensure_ascii=False, indent=2))
    return buffer.getvalue()


# ── Answers cache ─────────────────────────────────────────────────────────────
def load_answers(user_id: Optional[str]) -> dict:
    """Return dict of {"<topic>::<idx>": {"answer": str, "evaluation": dict|None}}."""
    client = get_client() if user_id else None
    if client is not None:
        try:
            res = (
                client.table("user_answers")
                .select("topic, q_index, answer, evaluation")
                .eq("user_id", user_id)
                .execute()
            )
            return {
                _cache_key(r["topic"], r["q_index"]): {
                    "answer": r.get("answer") or "",
                    "evaluation": r.get("evaluation"),
                }
                for r in (res.data or [])
            }
        except Exception:
            pass  # fall back to local
    answers_path, _ = _local_paths(user_id)
    return _read_json(answers_path)


def save_answer(
        user_id: Optional[str],
        topic: str,
        idx: int,
        answer: str,
        evaluation: Optional[dict],
        *,
        question: Optional[dict] = None,
        draft_only: bool = False,
) -> Optional[dict]:
    if question is not None and evaluation is not None:
        # Keep the exact answer that was graded if the editor is later saved as a draft.
        evaluation = {
            **evaluation,
            "_archive": {"question": question, "answer": answer,
                         "evaluated_at": datetime.now(timezone.utc).isoformat()},
        }
    client = get_client() if user_id else None
    if client is not None:
        row = {"user_id": user_id, "topic": topic, "q_index": idx, "answer": answer}
        if not draft_only:
            row["evaluation"] = evaluation
        try:
            table = client.table("user_answers")
            written = table.upsert(
                row,
                on_conflict="user_id,topic,q_index",
                ignore_duplicates=draft_only,
            ).execute()
            if draft_only and not written.data:
                # Another session may have evaluated this question since it was loaded.
                (table.update({"answer": answer})
                 .eq("user_id", user_id)
                 .eq("topic", topic)
                 .eq("q_index", idx)
                 .is_("evaluation", "null")
                 .execute())
            return evaluation
        except Exception as e:
            if question is not None:
                raise ValueError("Не вдалося зберегти оцінену відповідь у Supabase. Спробуйте ще раз.") from e
    answers_path, _ = _local_paths(user_id)
    cache = _read_json(answers_path)
    key = _cache_key(topic, idx)
    if draft_only and cache.get(key, {}).get("evaluation") is not None:
        return cache[key]["evaluation"]
    cache[key] = {"answer": answer, "evaluation": evaluation}
    if question is not None:
        _write_answer_json(answers_path, cache)
    else:
        _write_json(answers_path, cache)
    return evaluation


def delete_answer(user_id: Optional[str], topic: str, idx: int) -> None:
    client = get_client() if user_id else None
    if client is not None:
        try:
            (
                client.table("user_answers")
                .delete()
                .eq("user_id", user_id)
                .eq("topic", topic)
                .eq("q_index", idx)
                .execute()
            )
            return
        except Exception:
            pass
    answers_path, _ = _local_paths(user_id)
    cache = _read_json(answers_path)
    cache.pop(_cache_key(topic, idx), None)
    _write_json(answers_path, cache)


# ── Progress (current question index per topic) ───────────────────────────────
def load_progress(user_id: Optional[str]) -> dict:
    """Return dict of {"<topic>": current_idx}."""
    client = get_client() if user_id else None
    if client is not None:
        try:
            res = (
                client.table("user_progress")
                .select("topic, current_idx")
                .eq("user_id", user_id)
                .execute()
            )
            return {r["topic"]: int(r["current_idx"]) for r in
                    (res.data or [])}
        except Exception:
            pass
    _, progress_path = _local_paths(user_id)
    return _read_json(progress_path)


def save_progress(user_id: Optional[str], topic: str,
                  current_idx: int) -> None:
    client = get_client() if user_id else None
    if client is not None:
        try:
            client.table("user_progress").upsert(
                {
                    "user_id": user_id,
                    "topic": topic,
                    "current_idx": current_idx,
                },
                on_conflict="user_id,topic",
            ).execute()
            return
        except Exception:
            pass
    _, progress_path = _local_paths(user_id)
    progress = _read_json(progress_path)
    progress[topic] = current_idx
    _write_json(progress_path, progress)


# ── User stats & streak ───────────────────────────────────────────────────────
DEFAULT_STATS = {
    "streak": 0,
    "last_activity_date": None,
    "frozen_streak": 0,
    "recovery_progress": 0,
    "xp": 0,
    "level": 1,
    "badges": [],
}


def load_user_stats(user_id: Optional[str]) -> dict:
    """Return dict of user stats (streak, xp, level, badges, etc.)."""
    client = get_client() if user_id else None
    if client is not None:
        try:
            res = (
                client.table("user_stats")
                .select(
                    "streak, last_activity_date, frozen_streak, recovery_progress, xp, level, badges")
                .eq("user_id", user_id)
                .limit(1)
                .execute()
            )
            if res.data:
                row = res.data[0]
                return {
                    "streak": int(row.get("streak") or 0),
                    "last_activity_date": str(
                        row["last_activity_date"]) if row.get(
                        "last_activity_date") else None,
                    "frozen_streak": int(row.get("frozen_streak") or 0),
                    "recovery_progress": int(
                        row.get("recovery_progress") or 0),
                    "xp": int(row.get("xp") or 0),
                    "level": int(row.get("level") or 1),
                    "badges": list(row.get("badges") or []),
                }
        except Exception:
            pass  # fall back to local
    saved = _read_json(_stats_path(user_id))
    return {
        "streak": int(saved.get("streak", 0)),
        "last_activity_date": saved.get("last_activity_date"),
        "frozen_streak": int(saved.get("frozen_streak", 0)),
        "recovery_progress": int(saved.get("recovery_progress", 0)),
        "xp": int(saved.get("xp", 0)),
        "level": int(saved.get("level", 1)),
        "badges": list(saved.get("badges", [])),
    }


def save_user_stats(user_id: Optional[str], stats: dict) -> None:
    """Save user stats to Supabase and local fallback."""
    client = get_client() if user_id else None
    if client is not None:
        try:
            client.table("user_stats").upsert(
                {
                    "user_id": user_id,
                    "streak": int(stats.get("streak") or 0),
                    "last_activity_date": stats.get("last_activity_date"),
                    "frozen_streak": int(stats.get("frozen_streak") or 0),
                    "recovery_progress": int(
                        stats.get("recovery_progress") or 0),
                    "xp": int(stats.get("xp") or 0),
                    "level": int(stats.get("level") or 1),
                    "badges": list(stats.get("badges") or []),
                },
                on_conflict="user_id",
            ).execute()
        except Exception:
            pass
    _write_json(_stats_path(user_id), stats)
