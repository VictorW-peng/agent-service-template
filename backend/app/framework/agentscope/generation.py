"""Validate independent application and deployment settings before starting a service."""
import json
import re
from inspect import iscoroutine
from typing import Literal
from copy import deepcopy

from agentscope.model import OpenAIChatModel
from pydantic import BaseModel, ConfigDict, JsonValue, PydanticUserError, TypeAdapter, ValidationError

from ..extensions import Thinking as RunThinking
from ..runtime.errors import ThinkingPolicyError


STANDARD = {"temperature", "top_p", "max_tokens"}
PROTECTED = STANDARD | {
    "model", "messages", "tools", "tool_choice", "parallel_tool_calls", "functions", "function_call",
    "stream", "stream_options", "max_completion_tokens", "extra_body", "extra_headers", "extra_query",
    "base_url", "api_key", "authorization", "headers", "credential", "credentials", "client",
    "client_kwargs", "http_client", "timeout", "max_retries", "default_headers", "default_query",
    "organization", "project", "auth", "access_token", "password", "api_version",
    "api_base", "api_type", "api_token", "token", "client_options", "client_config", "http_headers",
    "api-key", "x-api-key", "proxy", "proxies", "webhook_secret", "azure_endpoint", "azure_ad_token",
}
JSON_VALUE = TypeAdapter(JsonValue, config=ConfigDict(allow_inf_nan=False))


def check_extension_schema(schema, path):
    """Require eager validation and declared fields throughout the input schema."""
    if isinstance(schema, (list, tuple)):
        for item in schema:
            check_extension_schema(item, path)
    elif isinstance(schema, dict):
        kind = schema.get("type")
        # Pydantic defers Iterable item validation until consumption. We send the original JSON.
        if kind == "generator":
            raise ValueError(f"{path}: use list[T] instead of a lazy iterable")
        if kind == "list" and "items_schema" not in schema:
            raise ValueError(f"{path}: declare array items with list[T]")
        if kind in ("dict", "any"):
            raise ValueError(f"{path}: declare object fields with a Pydantic model")
        # Alias paths consume a whole input object while validating only one leaf.
        alias = schema.get("validation_alias")
        if isinstance(alias, list):
            paths = alias if alias and isinstance(alias[0], list) else [alias]
            if any(len(parts) > 1 for parts in paths):
                raise ValueError(f"{path}: declare nested fields instead of multi-level aliases")
        for key, child in schema.items():
            # Field names (including "metadata" or "default") are business-defined.
            if isinstance(kind, str) and key in ("metadata", "serialization", "default"):
                continue
            check_extension_schema(child, path)


def extension_types(declarations):
    if not isinstance(declarations, dict):
        raise ValueError("generation_extensions must be a dictionary")
    adapters = {}
    for key, annotation in declarations.items():
        if not isinstance(key, str) or not key.strip() or key.lower() in PROTECTED:
            raise ValueError(f"generation_extensions.{key}: invalid or protected field")
        try:
            adapter = TypeAdapter(annotation)
            if not adapter.pydantic_complete:
                raise ValueError
        except (TypeError, ValueError, PydanticUserError):
            raise ValueError(f"generation_extensions.{key}: invalid type") from None
        check_extension_schema(adapter.core_schema, f"generation_extensions.{key}")
        adapters[key] = adapter
    return adapters


def validate_values(source, values, adapters):
    if not isinstance(values, dict):
        raise ValueError(f"{source} must be a JSON object")
    for key, value in values.items():
        path = f"{source}.{key}"
        if key not in STANDARD and key not in adapters:
            raise ValueError(f"{path}: undeclared parameter")
        if value is None:
            continue
        try:
            JSON_VALUE.validate_python(value, strict=True)
            if key in STANDARD:
                OpenAIChatModel.Parameters.model_validate({key: value}, strict=True)
            else:
                adapters[key].validate_python(value, strict=True, extra="forbid")
        except ValidationError as exc:
            error = exc.errors(include_input=False)[0]
            location = error["loc"]
            if key in STANDARD and location[:1] == (key,):
                location = location[1:]
            field = ".".join([path, *map(str, location)])
            raise ValueError(f"{field}: {error['type']}") from None


class EnableThinking(BaseModel, strict=True, extra="forbid"):
    enable_thinking: bool


class Thinking(BaseModel, strict=True, extra="forbid"):
    thinking: bool


class DirectThinking(BaseModel, strict=True, extra="forbid"):
    type: Literal["enabled", "disabled"]


FIXED = "fixed"  # Verified always-on template, no request switch.
DIRECT = "thinking.type"
CONTROLS = {
    DIRECT: DirectThinking,
    "chat_template_kwargs.thinking": Thinking,
    "chat_template_kwargs.enable_thinking": EnableThinking,
}


def official_endpoint(url):
    # Match the entire authority and path. Reject userinfo, lookalikes, query
    # strings and fragments (including empty ones) before URL normalization.
    return bool(re.fullmatch(r"(?ai:https://api\.deepseek\.com)(?::443)?(?:/v1)?/?", url or ""))


def mapped_effort(official, level):
    return "high" if official and level == "medium" else level


def thinking_field(environ):
    if "MODEL_THINKING_PARAM" not in environ and official_endpoint(environ.get("OPENAI_BASE_URL")):
        return DIRECT
    name = environ.get("MODEL_THINKING_PARAM") or "none"
    if name == "none":
        return None
    if name != FIXED and name not in CONTROLS:
        raise ValueError("MODEL_THINKING_PARAM: unsupported template parameter")
    return name


def thinking_default(generation, field):
    if field == FIXED:
        return True
    if not field:
        return None
    key, option = field.split(".")
    value = generation.get("extra_body", {}).get(key, {}).get(option)
    if field == DIRECT and value is not None:
        return value == "enabled"
    return value


def resolve_generation(business, environ):
    official = official_endpoint(environ.get("OPENAI_BASE_URL"))
    length = environ.get("MODEL_MAX_TOKENS_FIELD") or "max_completion_tokens"
    if length not in {"max_tokens", "max_completion_tokens"}:
        raise ValueError("MODEL_MAX_TOKENS_FIELD must be max_tokens or max_completion_tokens")
    adapters = extension_types(business.generation_extensions)
    validate_values("generation_defaults", business.generation_defaults, adapters)
    if field := thinking_field(environ):
        for key in ("thinking", "chat_template_kwargs"):
            if key in adapters:
                raise ValueError(f"MODEL_THINKING_PARAM conflicts with generation_extensions.{key}")
        if "reasoning_effort" in adapters:
            raise ValueError("MODEL_THINKING_PARAM conflicts with generation_extensions.reasoning_effort")
        levels = Literal["low", "medium", "high", "max"] if official else Literal["low", "medium", "high"]
        adapters["reasoning_effort"] = TypeAdapter(levels)
        if field != FIXED:
            adapters[field.split(".")[0]] = TypeAdapter(CONTROLS[field])
    try:
        overrides = json.loads(environ.get("MODEL_GENERATION_PARAMS") or "{}")
    except ValueError:
        raise ValueError("MODEL_GENERATION_PARAMS: invalid JSON") from None
    validate_values("MODEL_GENERATION_PARAMS", overrides, adapters)
    if field and "reasoning_effort" in overrides:
        overrides["reasoning_effort"] = mapped_effort(official, overrides["reasoning_effort"])
    if field and field != FIXED:
        key, option = field.split(".")
        overrides.setdefault(key, {option: "enabled" if field == DIRECT else True})
        if overrides.get("reasoning_effort") and (overrides[key] or {}).get(option) in (False, "disabled"):
            raise ValueError("MODEL_GENERATION_PARAMS.reasoning_effort requires thinking")
    params = {}
    extra = {}
    for key, value in (business.generation_defaults | overrides).items():
        if value is None:
            continue
        if key in STANDARD:
            params[length if key == "max_tokens" else key] = value
        else:
            extra[key] = deepcopy(value)
    if extra:
        params["extra_body"] = extra
    return params


RESERVED = {"thinking", "chat_template_kwargs", "reasoning_effort"}


def run_generation(deployment, field, official, resolver, context, observation):
    """Resolve once, without sharing a mutable parameter object between runs."""
    params = deepcopy(deployment)
    extra = params.get("extra_body", {})
    mode = "inherit"
    try:
        policy = resolver(context) if resolver is not None else None
        if iscoroutine(policy):
            policy.close()
        if policy is not None:
            if (type(policy) is not RunThinking or type(policy.mode) is not str
                    or policy.mode not in {"auto", "on", "off", "low", "medium", "high", "max"}):
                raise ThinkingPolicyError()
            mode = policy.mode
            if ((not field and mode != "auto") or (field == FIXED and mode == "off")
                    or (mode == "max" and not official)):
                raise ThinkingPolicyError()
            for key in RESERVED:
                extra.pop(key, None)
            if mode != "auto" and field != FIXED:
                key, option = field.split(".")
                enabled = mode != "off"
                extra[key] = {option: ("enabled" if enabled else "disabled") if field == DIRECT else enabled}
            if mode not in {"auto", "on", "off"}:
                extra["reasoning_effort"] = mapped_effort(official, mode)
            if extra:
                params["extra_body"] = extra
            else:
                params.pop("extra_body", None)
    except Exception:
        if observation:
            observation.log("thinking.policy", status="rejected")
        raise ThinkingPolicyError() from None
    enabled = thinking_default(params, field)
    if official and field == DIRECT and enabled is None:
        enabled = True
    if observation and (official or resolver is not None):
        mapped = extra.get("reasoning_effort") if field else None
        observation.log("thinking.policy", stage=mode, reason=mapped or "default",
                        status={True: "enabled", False: "disabled", None: "unknown"}[enabled])
    return params, enabled
