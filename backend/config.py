"""Load backend-local development settings without depending on the launch directory."""

from pathlib import Path

from dotenv import load_dotenv


_BACKEND_ENV_FILE = Path(__file__).resolve().with_name(".env")


def load_backend_env() -> None:
    # Environment variables supplied by the host take precedence over .env.
    load_dotenv(dotenv_path=_BACKEND_ENV_FILE)
