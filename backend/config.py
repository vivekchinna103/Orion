"""Load local settings without depending on the process launch directory."""

import asyncio
import sys
from pathlib import Path

from dotenv import load_dotenv


_BACKEND_ENV_FILE = Path(__file__).resolve().with_name(".env")
_NEON_ENV_FILE = Path(__file__).resolve().parents[1] / ".env.local"


def configure_asyncio_runtime() -> None:
    """Use the event loop required by Psycopg async connections on Windows."""
    if sys.platform == "win32" and hasattr(asyncio, "WindowsSelectorEventLoopPolicy"):
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


configure_asyncio_runtime()


def load_backend_env() -> None:
    # Environment variables supplied by the host always take precedence.
    # Neon CLI manages root .env.local; backend/.env supplies non-Neon local
    # secrets and settings that are intentionally outside Neon management.
    load_dotenv(dotenv_path=_NEON_ENV_FILE)
    load_dotenv(dotenv_path=_BACKEND_ENV_FILE)
