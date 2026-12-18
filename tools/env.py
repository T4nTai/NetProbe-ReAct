"""Load the repository's ``.env`` so every module sees the same settings."""

from __future__ import annotations

from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load_env() -> None:
    """Load ``.env`` from the repo root. Variables already set in the shell take precedence."""
    if ENV_FILE.is_file():
        from dotenv import load_dotenv

        load_dotenv(ENV_FILE, override=False)
