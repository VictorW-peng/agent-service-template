"""Validate all fixed endpoints before opening either discovery source."""
import json
from pathlib import Path

from .declarations import POLICY_FIELDS, service_policies
from .nacos import Binding, Endpoint, RegistryError, credentials, endpoint_headers, http_url, tool_names


def _unique(pairs):
    result = {}
    for position, (key, value) in enumerate(pairs, 1):
        if key in result:
            raise ValueError(f"AGENT_STATIC_MCP_FILE: duplicate JSON key at object entry {position}")
        result[key] = value
    return result


def _entry(name, value):
    if not name.strip() or not isinstance(value, dict):
        raise RegistryError("invalid service name or binding")
    if value.keys() - POLICY_FIELDS - {"url", "transport", "tools", "modelTools", "headersFromEnv", "credentialOrigin"}:
        raise RegistryError("unknown field")
    field = "url"
    try:
        url = str(http_url(value.get("url")))
        field = "transport"
        transport = value.get(field)
        if transport not in ("streamable_http", "sse"):
            raise RegistryError("expected streamable_http or sse")
        field = "tools"
        tools = tool_names(value.get(field))
        if any("*" in tool for tool in tools):
            raise RegistryError("wildcard not allowed")
        field = "modelTools"
        model = tool_names(value.get(field, []))
        if not model <= tools:
            raise RegistryError("exceeds approved tools")
        field = "headersFromEnv/credentialOrigin"
        origin, refs = credentials(value)
        if not refs and ("headersFromEnv" in value or "credentialOrigin" in value):
            raise RegistryError("omit both fields without credentials")
        binding = Binding(name, None, tools, model, name, origin, refs, *service_policies(value, tools))
        return binding, Endpoint(url, transport, endpoint_headers(binding, url), {})
    except RegistryError as exc:
        raise RegistryError(f"{field}: {exc}") from None


def load_static(path: Path | None) -> dict[str, tuple[Binding, Endpoint]]:
    if path is None:
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique)
    except (OSError, UnicodeError):
        raise ValueError("AGENT_STATIC_MCP_FILE: cannot read UTF-8 file") from None
    except json.JSONDecodeError as exc:
        raise ValueError(f"AGENT_STATIC_MCP_FILE: invalid JSON at {exc.lineno}:{exc.colno}") from None
    if not isinstance(raw, dict):
        raise ValueError("AGENT_STATIC_MCP_FILE: expected service object")
    result = {}
    for position, (name, value) in enumerate(raw.items(), 1):
        try:
            result[name] = _entry(name, value)
        except (RegistryError, ValueError) as exc:
            raise ValueError(f"AGENT_STATIC_MCP_FILE service entry {position}: {exc}") from None
    return result
