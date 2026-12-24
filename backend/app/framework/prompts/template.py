"""Zero-dependency strict literal template rendering and safe prompt file reading."""
import ntpath
import re
from collections.abc import Mapping
from pathlib import Path

_PROMPT_PLACEHOLDER = re.compile(r"\{\{([A-Za-z_][A-Za-z0-9_]*)\}\}")


def _parse_prompt_template(template: str) -> tuple[tuple[tuple[str, str | None], ...], frozenset[str]]:
    if not isinstance(template, str):
        raise TypeError("Prompt template must be text")
    if "\x00" in template:
        raise ValueError("Prompt template must not contain NUL bytes")
    parts: list[tuple[str, str | None]] = []
    keys: set[str] = set()
    position = 0
    while True:
        start = template.find("{{", position)
        if start == -1:
            if position < len(template):
                parts.append((template[position:], None))
            break
        if start > position:
            parts.append((template[position:start], None))
        match = _PROMPT_PLACEHOLDER.match(template, start)
        if match is None:
            raise ValueError("Invalid prompt template placeholder syntax")
        key = match.group(1)
        keys.add(key)
        parts.append(("", key))
        position = match.end()
    return tuple(parts), frozenset(keys)


def template_placeholders(template: str) -> frozenset[str]:
    """Validate {{key}} placeholder syntax and return declared parameter names."""
    _, declared = _parse_prompt_template(template)
    return declared


def render_template(template: str, params: Mapping[str, str] | None = None) -> str:
    """Strictly substitute literal {{key}} placeholders in a single pass."""
    parts, declared = _parse_prompt_template(template)
    if params is None:
        values: dict[str, str] = {}
    elif isinstance(params, Mapping):
        values = dict(params)
    else:
        raise TypeError("Prompt template parameters must be a mapping")
    missing = declared - values.keys()
    if missing:
        raise ValueError("Missing prompt template parameters: " + ", ".join(sorted(missing)))
    extra = values.keys() - declared
    if extra:
        raise ValueError("Unexpected prompt template parameters: " + ", ".join(sorted(extra)))
    for key, value in values.items():
        if type(value) is not str:
            raise TypeError(f"Prompt template parameter {key!r} must be a string")
        if "\x00" in value:
            raise ValueError(f"Prompt template parameter {key!r} must not contain NUL bytes")
    return "".join(literal if key is None else values[key] for literal, key in parts)


def validate_prompt_path(relative: str) -> str:
    """Validate a canonical POSIX-style relative path beneath a prompt root."""
    if not isinstance(relative, str) or not relative or "\x00" in relative or "\\" in relative:
        raise ValueError(f"Invalid prompt path: {relative!r}")
    if relative.startswith("/") or relative.endswith("/"):
        raise ValueError(f"Invalid prompt path: {relative!r}")
    parts = relative.split("/")
    for part in parts:
        if (not part or part in (".", "..") or part.endswith((".", " "))
                or ":" in part or ntpath.isreserved(part)):
            raise ValueError(f"Invalid prompt path: {relative!r}")
    return relative


def read_prompt_file(root: Path, relative: str) -> str:
    """Read a UTF-8 prompt file strictly contained within root, blocking symlink escapes."""
    normalized = validate_prompt_path(relative)
    try:
        base = root.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"Prompt directory is unavailable: {root}") from exc
    if not base.is_dir():
        raise ValueError(f"Prompt directory is unavailable: {root}")
    candidate = root.joinpath(*normalized.split("/"))
    try:
        resolved = candidate.resolve(strict=True)
    except OSError as exc:
        raise ValueError(f"Prompt file not found: {normalized}") from exc
    if not resolved.is_relative_to(base):
        raise ValueError(f"Prompt path escapes prompt root: {normalized}")
    if not resolved.is_file():
        raise ValueError(f"Prompt path is not a regular file: {normalized}")
    try:
        text = resolved.read_bytes().decode("utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValueError(f"Prompt file is not valid UTF-8 text: {normalized}") from exc
    if "\x00" in text:
        raise ValueError(f"Prompt file contains NUL bytes: {normalized}")
    return text.replace("\r\n", "\n").replace("\r", "\n")
