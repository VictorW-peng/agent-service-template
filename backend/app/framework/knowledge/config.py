"""Read the deployment's private knowledge bindings before opening any service."""
import json
import os
from typing import Literal
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from ..config import paths
from ..runtime.errors import valid_public_text


def valid_name(value):
    return valid_public_text(value) and value == value.strip()


class Binding(BaseModel, strict=True, extra="forbid", frozen=True):
    id: str
    enabled: bool


class KnowledgeConfig(BaseModel, strict=True, extra="forbid", frozen=True, allow_inf_nan=False):
    base_url: str
    key_env: str = Field(pattern=r"^[a-zA-Z_][a-zA-Z_0-9]*$")
    timeout_seconds: float = Field(gt=0)
    mode: Literal["auto", "agentic", "combined"]
    match_count: int = Field(ge=1, le=200)
    vector_threshold: float = Field(ge=0, le=1)
    max_chunk_chars: int = Field(gt=0)
    max_total_chars: int = Field(gt=0)
    libraries: dict[str, Binding] = Field(min_length=1)

    @field_validator("base_url")
    @classmethod
    def check_endpoint(cls, value):
        parts = urlsplit(value)
        if (parts.scheme not in ("http", "https") or not parts.hostname or parts.port == 0
                or parts.username is not None or any(c.isspace() or c in "\\?#" for c in value)):
            raise ValueError
        try:
            return str(httpx.URL(value)).rstrip("/")
        except httpx.InvalidURL:
            raise ValueError from None

    @field_validator("libraries")
    @classmethod
    def check_bindings(cls, libraries):
        ids = {library.id for library in libraries.values()}
        if len(ids) != len(libraries) or not all(map(valid_name, (*libraries, *ids))):
            raise ValueError
        return libraries


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def load_config() -> KnowledgeConfig | None:
    if not (name := os.getenv("AGENT_KNOWLEDGE_CONFIG", "").strip()):
        return None
    try:
        path = (paths.ROOT / name).resolve(strict=True)
        if not path.is_relative_to(paths.ROOT) or not path.is_file():
            raise ValueError
        data = json.loads(path.read_text("utf-8-sig"), object_pairs_hook=_unique)
        if isinstance(data, dict) and data.get("mode") == "off" and data.keys() <= KnowledgeConfig.model_fields.keys():
            return None
        config = KnowledgeConfig.model_validate(data)
    except ValidationError as error:
        field = error.errors(include_input=False)[0]["loc"][:1]
        item = field[0] if field and field[0] in KnowledgeConfig.model_fields else "field"
        raise ValueError(f"AGENT_KNOWLEDGE_CONFIG invalid {item}") from None
    except (OSError, ValueError, RecursionError):
        raise ValueError("AGENT_KNOWLEDGE_CONFIG invalid file") from None
    key = os.getenv(config.key_env, "")
    if not key.isascii() or not key.isprintable() or not key.strip() or key.strip() != key:
        raise ValueError("AGENT_KNOWLEDGE_CONFIG invalid key_env")
    return config
