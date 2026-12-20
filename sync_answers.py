"""Copy one account's evaluated answers from Supabase to this checkout."""

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

from services.supabase_client import get_client
from services.user_store import sync_answer_archive


def main() -> int:
    project_dir = Path(__file__).resolve().parent
    load_dotenv(project_dir / ".env")
    username = (os.getenv("ANSWERS_SYNC_USERNAME") or os.getenv("ADMIN_USERNAMES", "")).strip().lower()
    if not username or "," in username:
        raise ValueError("Set ANSWERS_SYNC_USERNAME to a single app username in .env.")

    client = get_client()
    if client is None:
        raise ValueError("Set SUPABASE_URL and SUPABASE_KEY in .env.")
    users = client.table("users").select("id").eq("username", username).limit(1).execute().data
    if not users:
        raise ValueError("The configured username was not found in Supabase.")

    question_bank = json.loads((project_dir / "data" / "questions_bank.json").read_text(encoding="utf-8"))
    return sync_answer_archive(client, users[0]["id"], question_bank)


if __name__ == "__main__":
    try:
        print(f"Updated answer files: {main()}")
    except Exception as error:
        print(f"Answer sync failed: {error}", file=sys.stderr)
        raise SystemExit(1) from None
