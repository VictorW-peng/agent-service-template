"""Business-owned prompt declarations."""
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType

from ..runtime.errors import valid_public_text
from .template import validate_prompt_path


@dataclass(frozen=True, kw_only=True)
class BusinessPrompts:
    """Business-maintained prompt assets: one manifest and its dynamic templates."""

    bundle: str
    requirements: Mapping[str, str] = field(default_factory=dict)
    compression: str | None = None
    public_instructions: bool | None = None

    def __post_init__(self):
        if self.public_instructions is not None and type(self.public_instructions) is not bool:
            raise ValueError("BusinessPrompts.public_instructions must be boolean")
        if not isinstance(self.bundle, str):
            raise ValueError("BusinessPrompts.bundle must be a relative path")
        validate_prompt_path(self.bundle)
        if not isinstance(self.requirements, Mapping):
            raise ValueError("BusinessPrompts.requirements must be a mapping")
        requirements = dict(self.requirements)
        for name, path in requirements.items():
            if not valid_public_text(name) or name != name.strip():
                raise ValueError(f"Invalid requirement prompt name: {name!r}")
            validate_prompt_path(path)
        object.__setattr__(self, "requirements", MappingProxyType(requirements))
        if self.compression is not None:
            validate_prompt_path(self.compression)
