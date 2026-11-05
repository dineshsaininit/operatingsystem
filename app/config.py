import os
import re
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def database_url() -> str:
    """Return a SQLAlchemy URL for DATABASE_URL, or local SQLite when it is unset.

    Accepts the string exactly as Neon's console shows it, including the
    psql 'postgresql://...' form.
    """
    raw = os.getenv("DATABASE_URL", "").strip()
    if not raw:
        return f"sqlite:///{BASE_DIR / 'task_assigner.db'}"
    match = re.search(r"postgres(?:ql)?(?:\+\w+)?://[^\s'\"]+", raw)
    if match:
        return re.sub(r"^postgres(?:ql)?(?:\+\w+)?://", "postgresql+psycopg://", match.group())
    return raw


# Tried in order. Models can be overridden in .env if a provider retires one.
LLM_PROVIDERS = [
    {
        "name": "Groq",
        "url": "https://api.groq.com/openai/v1/chat/completions",
        "key_env": "GROQ_API_KEY",
        "model": os.getenv("GROQ_MODEL", "openai/gpt-oss-120b"),
    },
    {
        "name": "Mistral",
        "url": "https://api.mistral.ai/v1/chat/completions",
        "key_env": "MISTRAL_API_KEY",
        "model": os.getenv("MISTRAL_MODEL", "mistral-small-latest"),
    },
    {
        "name": "Google",
        "url": "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
        "key_env": "GOOGLE_API_KEY",
        "model": os.getenv("GOOGLE_MODEL", "gemini-flash-latest"),
    },
]
