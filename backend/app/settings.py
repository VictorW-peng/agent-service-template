from pathlib import Path
import os
import tomllib

from dotenv import load_dotenv


BACKEND = Path(__file__).resolve().parents[1]
load_dotenv(BACKEND.parent / ".env")
with (BACKEND / "pyproject.toml").open("rb") as manifest:
    PROJECT = tomllib.load(manifest)["project"]

MODEL_ENV = ("OPENAI_BASE_URL", "OPENAI_API_KEY", "OPENAI_MODEL")


def missing_settings() -> list[str]:
    return [name for name in MODEL_ENV if not os.getenv(name, "").strip()]
