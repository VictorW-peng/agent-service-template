"""Select exact JSON evidence from already validated model values."""
import re
from dataclasses import dataclass
from typing import Literal

from .runtime.errors import BusinessFailure, valid_public_text


class RetentionFailed(BusinessFailure):
    code = "retention_failed"
    public_message = "完整结果缺少声明的必保字段。"


def tokens(path):
    if not valid_public_text(path, allow_blank=True) or (path and not path.startswith("/")) or re.search("~[^01]|~$", path):
        raise ValueError("Invalid retention JSON Pointer")
    parts = [key.replace("~1", "/").replace("~0", "~") for key in path.split("/")[1:]]
    if any(key in {"*", "-"} or re.fullmatch("-[0-9]+", key) for key in parts):
        raise ValueError("Unsupported retention index")
    return parts


@dataclass(frozen=True, kw_only=True)
class Keep:
    scope: Literal["session", "object"]
    fields: tuple[str, ...]
    evidence: tuple[str, ...] = ()
    each: str | None = None

    def __post_init__(self):
        if self.scope not in ("session", "object") or not self.fields:
            raise ValueError("Keep requires a valid scope and fields")
        if not isinstance(self.fields, tuple) or not isinstance(self.evidence, tuple):
            raise ValueError("Keep paths must be tuples")
        if self.each is not None:
            tokens(self.each)
        paths = self.fields + self.evidence
        for path in paths:
            tokens(path)
        if len(paths) != len(set(paths)):
            raise ValueError("Duplicate Keep path")


def validate(retain, schema=None):
    if not isinstance(retain, tuple) or not all(isinstance(k, Keep) for k in retain):
        raise ValueError("retain must be a tuple of Keep declarations")
    seen = set()
    for keep in retain:
        for path in keep.fields + keep.evidence:
            key = keep.scope, keep.each, path
            if key in seen:
                raise ValueError("Duplicate retention selection")
            seen.add(key)
            if schema is not None:
                prefix = [] if keep.each is None else [*tokens(keep.each), None]
                if not possible(schema, schema, prefix + tokens(path)):
                    raise ValueError(f"Unknown retention path {key}")


def possible(root, node, parts):
    if not parts or node is True:
        return True
    if not node:
        return node == {}
    if "$ref" in node:
        node = select(root, node["$ref"][1:])
    for union in ("anyOf", "oneOf"):
        if union in node:
            return any(possible(root, branch, parts) for branch in node[union])
    key, *rest = parts
    if node.get("type") == "array":
        return (key is None or is_index(key)) and possible(root, node.get("items", {}), rest)
    if node.get("type") == "object" and key is not None:
        child = node.get("properties", {}).get(key, node.get("additionalProperties", True))
        return possible(root, child, rest)
    return "type" not in node


def is_index(key):
    return re.fullmatch("0|[1-9][0-9]*", key) is not None


def select(value, path):
    for key in tokens(path):
        if isinstance(value, list) and is_index(key):
            value = value[int(key)]
        elif isinstance(value, dict):
            value = value[key]
        else:
            raise KeyError
    return value


def extract(retain, value, context):
    result = []
    for number, keep in enumerate(retain):
        if keep.scope == "object" and context is None:
            continue
        try:
            rows = [value] if keep.each is None else select(value, keep.each)
            if not isinstance(rows, list):
                raise ValueError
            for index, row in enumerate(rows):
                result.append(dict(scope=keep.scope, each=keep.each, index=index,
                                   fields={p: select(row, p) for p in keep.fields},
                                   evidence={p: select(row, p) for p in keep.evidence}))
        except (KeyError, ValueError, IndexError):
            raise RetentionFailed(f"retain[{number}]") from None
    return result
