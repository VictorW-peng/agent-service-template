"""Strict input/output contract inspection, schema generation, and raw JSON pre-validation."""
from __future__ import annotations

import math
import types
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from enum import Enum
from inspect import Parameter, iscoroutinefunction, signature
from types import MappingProxyType
from typing import Annotated, Any, Literal, Union, get_args, get_origin, get_type_hints
from uuid import UUID

from mcp.types import ToolAnnotations
from pydantic import BaseModel, ConfigDict, ValidationError, create_model
from pydantic.fields import FieldInfo

from ..integrations import ListResult, ResultMeta
from ..runtime.errors import valid_public_text

_ALLOWED_RETURN_LEAF_TYPES = (
    str,
    int,
    float,
    bool,
    type(None),
    datetime,
    date,
    time,
    Decimal,
    UUID,
)

_FORBIDDEN_MAPPING_TYPES = (dict, Mapping, MutableMapping)
_SEQUENCE_ORIGINS = (list, set, frozenset, Sequence)


class InputValidationError(Exception):
    """Raised when raw MCP tool arguments fail strict pre-validation or Pydantic binding."""

    def __init__(self, message: str, *, declared_fields: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.public_message = message
        self.declared_fields = declared_fields


def _unwrap_annotated(annotation: Any) -> Any:
    while get_origin(annotation) is Annotated:
        args = get_args(annotation)
        if not args:
            break
        annotation = args[0]
    return annotation


def _is_pydantic_model_type(tp: Any) -> bool:
    return isinstance(tp, type) and issubclass(tp, BaseModel)


def _validate_return_type(annotation: Any, *, path: str, visited: set[type[BaseModel]]) -> None:
    tp = _unwrap_annotated(annotation)
    if tp is Any or tp is object or tp is Parameter.empty:
        raise ValueError(f"{path}: Any/object is forbidden in strict MCP return models")

    origin = get_origin(tp)
    if origin is None:
        if tp in _ALLOWED_RETURN_LEAF_TYPES:
            return
        if isinstance(tp, type) and issubclass(tp, Enum):
            return
        if _is_pydantic_model_type(tp):
            if tp is BaseModel or tp is ListResult:
                raise ValueError(f"{path}: unparameterized BaseModel/ListResult is forbidden")
            _validate_model_recursive(tp, path=path, visited=visited)
            return
        if tp in _FORBIDDEN_MAPPING_TYPES or tp in (list, tuple, set, frozenset, Sequence):
            raise ValueError(f"{path}: untyped mapping or container ({tp!r}) is forbidden")
        raise ValueError(f"{path}: unsupported return field type {tp!r}")

    if origin is Literal:
        args = get_args(tp)
        if not args or any(not isinstance(val, (str, int, bool, type(None), Enum)) for val in args):
            raise ValueError(f"{path}: Literal values must be primitive constants")
        return

    if origin in (Union, types.UnionType):
        for branch in get_args(tp):
            _validate_return_type(branch, path=path, visited=visited)
        return

    if origin in _FORBIDDEN_MAPPING_TYPES or (isinstance(origin, type) and issubclass(origin, Mapping)):
        raise ValueError(f"{path}: dict/Mapping types are forbidden in strict MCP return models")

    if origin in _SEQUENCE_ORIGINS:
        args = get_args(tp)
        if len(args) != 1:
            raise ValueError(f"{path}: sequence type must specify an element type")
        _validate_return_type(args[0], path=f"{path}[]", visited=visited)
        return

    if origin is tuple:
        args = get_args(tp)
        if not args:
            raise ValueError(f"{path}: untyped tuple is forbidden")
        if len(args) == 2 and args[1] is Ellipsis:
            _validate_return_type(args[0], path=f"{path}[]", visited=visited)
        else:
            for idx, item_tp in enumerate(args):
                _validate_return_type(item_tp, path=f"{path}[{idx}]", visited=visited)
        return

    raise ValueError(f"{path}: unsupported generic return type {tp!r}")


def _validate_model_recursive(model: type[BaseModel], *, path: str, visited: set[type[BaseModel]]) -> None:
    if model in visited:
        return
    if model.model_config.get("extra") != "forbid":
        raise ValueError(f"{path}: return model {model.__name__} must set model_config extra='forbid'")
    visited.add(model)
    for field_name, field_info in model.model_fields.items():
        _validate_return_type(field_info.annotation, path=f"{path}.{field_name}", visited=visited)


def validate_strict_return_model(annotation: Any) -> type[BaseModel]:
    """Verify a tool return annotation is a strict BaseModel containing top-level ResultMeta."""
    tp = _unwrap_annotated(annotation)
    if not _is_pydantic_model_type(tp) or tp is BaseModel or tp is ListResult:
        raise ValueError("Exposed MCP tool must declare a concrete strict Pydantic BaseModel return type")
    if tp.model_config.get("extra") != "forbid":
        raise ValueError(f"Return model {tp.__name__} must set extra='forbid'")
    meta_field = tp.model_fields.get("result_meta")
    if meta_field is None or _unwrap_annotated(meta_field.annotation) is not ResultMeta:
        raise ValueError(f"Return model {tp.__name__} must declare top-level result_meta: ResultMeta")
    visited: set[type[BaseModel]] = set()
    _validate_model_recursive(tp, path=tp.__name__, visited=visited)
    return tp


def _validate_input_type(annotation: Any, *, path: str, visited: set[type[BaseModel]]) -> None:
    tp = _unwrap_annotated(annotation)
    if tp is Any or tp is object or tp is Parameter.empty:
        raise ValueError(f"{path}: input parameter must declare a concrete type (Any/object forbidden)")
    origin = get_origin(tp)
    if origin is None:
        if tp in _ALLOWED_RETURN_LEAF_TYPES:
            return
        if isinstance(tp, type) and issubclass(tp, Enum):
            return
        if _is_pydantic_model_type(tp):
            if tp in visited:
                return
            if tp.model_config.get("extra") != "forbid":
                raise ValueError(f"{path}: input model {tp.__name__} must set extra='forbid'")
            visited.add(tp)
            for field_name, field_info in tp.model_fields.items():
                _validate_input_type(field_info.annotation, path=f"{path}.{field_name}", visited=visited)
            return
        if tp in _FORBIDDEN_MAPPING_TYPES or tp in (list, tuple, set, frozenset, Sequence):
            raise ValueError(f"{path}: untyped container or dict is forbidden in MCP input parameters")
        raise ValueError(f"{path}: unsupported input parameter type {tp!r}")

    if origin is Literal:
        args = get_args(tp)
        if not args or any(not isinstance(val, (str, int, bool, type(None), Enum)) for val in args):
            raise ValueError(f"{path}: Literal values must be primitive constants")
        return

    if origin in (Union, types.UnionType):
        for branch in get_args(tp):
            _validate_input_type(branch, path=path, visited=visited)
        return

    if origin in _FORBIDDEN_MAPPING_TYPES or (isinstance(origin, type) and issubclass(origin, Mapping)):
        raise ValueError(f"{path}: dict/Mapping input parameters are forbidden")

    if origin in _SEQUENCE_ORIGINS:
        args = get_args(tp)
        if len(args) != 1:
            raise ValueError(f"{path}: sequence input type must specify an element type")
        _validate_input_type(args[0], path=f"{path}[]", visited=visited)
        return

    if origin is tuple:
        args = get_args(tp)
        if not args:
            raise ValueError(f"{path}: untyped tuple input is forbidden")
        if len(args) == 2 and args[1] is Ellipsis:
            _validate_input_type(args[0], path=f"{path}[]", visited=visited)
        else:
            for idx, item_tp in enumerate(args):
                _validate_input_type(item_tp, path=f"{path}[{idx}]", visited=visited)
        return

    raise ValueError(f"{path}: unsupported generic input type {tp!r}")


@dataclass(frozen=True)
class InspectedToolContract:
    """Normalized static input/output contract derived from a tool function."""

    name: str
    description: str
    is_async: bool
    injected_resource: str | None
    param_names: tuple[str, ...]
    param_types: Mapping[str, Any]
    input_model: type[BaseModel]
    return_model: type[BaseModel]
    is_list_result: bool
    input_schema: Mapping[str, Any]
    output_schema: Mapping[str, Any]


def inspect_tool_contract(fn: Callable[..., Any]) -> InspectedToolContract:
    """Inspect a tool function, strip @direct_tool(resource=...) client param, and build schemas."""
    if not callable(fn):
        raise ValueError("Exposed MCP tool must be callable")
    name = getattr(fn, "__name__", None)
    if not valid_public_text(name):
        raise ValueError("Exposed MCP tool must have a valid function name")
    description = getattr(fn, "__doc__", None)
    if not valid_public_text(description):
        raise ValueError(f"Exposed MCP tool '{name}' must have a non-empty docstring")

    direct = getattr(fn, "__direct_tool__", None)
    injected_resource: str | None = None
    sig = signature(fn)
    params = list(sig.parameters.values())
    is_async = iscoroutinefunction(fn)

    stripped_param_name: str | None = None
    if direct is not None:
        if getattr(direct, "http", None) is not None:
            raise ValueError(
                f"Exposed MCP tool '{name}' uses legacy @direct_tool(http=...); "
                "migrate to @direct_tool(resource=...) before exposing over /mcp"
            )
        resource = getattr(direct, "resource", None)
        if resource is not None:
            if not is_async or not params or params[0].kind != Parameter.POSITIONAL_ONLY:
                raise ValueError(
                    f"Exposed MCP tool '{name}' with @direct_tool(resource=...) must be async "
                    "and accept a positional-only HttpClient first parameter"
                )
            injected_resource = resource
            stripped_param_name = params[0].name
            params = params[1:]

    raw_annotations = getattr(fn, "__annotations__", {}) or {}
    filtered_annotations = {
        k: v for k, v in raw_annotations.items() if k != stripped_param_name
    }
    try:
        ns = getattr(fn, "__globals__", {})
        def _ann_holder() -> None:
            return None
        _ann_holder.__annotations__ = filtered_annotations
        hints = get_type_hints(_ann_holder, globalns=ns, include_extras=True)
    except Exception as exc:
        raise ValueError(f"Exposed MCP tool '{name}' has unresolvable type annotations: {exc}") from exc

    if "return" not in hints:
        raise ValueError(f"Exposed MCP tool '{name}' must declare an explicit return model annotation")
    return_model = validate_strict_return_model(hints["return"])

    model_fields: dict[str, Any] = {}
    param_types: dict[str, Any] = {}
    param_names: list[str] = []
    visited_input_models: set[type[BaseModel]] = set()

    for param in params:
        if param.kind not in (Parameter.POSITIONAL_OR_KEYWORD, Parameter.KEYWORD_ONLY):
            raise ValueError(
                f"Exposed MCP tool '{name}' parameter '{param.name}' must be a named parameter "
                "(positional-only, *args, and **kwargs are forbidden)"
            )
        if param.name not in hints:
            raise ValueError(f"Exposed MCP tool '{name}' parameter '{param.name}' must declare a type annotation")
        annotation = hints[param.name]
        _validate_input_type(annotation, path=f"{name}.{param.name}", visited=visited_input_models)
        param_names.append(param.name)
        param_types[param.name] = annotation
        if param.default is Parameter.empty:
            model_fields[param.name] = (annotation, ...)
        elif isinstance(param.default, FieldInfo):
            model_fields[param.name] = (annotation, param.default)
        else:
            model_fields[param.name] = (annotation, param.default)

    input_model = create_model(
        f"{name}_MCPInput",
        __config__=ConfigDict(extra="forbid"),
        **model_fields,
    )
    input_schema = input_model.model_json_schema()
    input_schema["type"] = "object"
    input_schema.setdefault("properties", {})
    input_schema["additionalProperties"] = False

    output_schema = return_model.model_json_schema()

    return InspectedToolContract(
        name=name.strip(),
        description=description.strip(),
        is_async=is_async,
        injected_resource=injected_resource,
        param_names=tuple(param_names),
        param_types=MappingProxyType(param_types),
        input_model=input_model,
        return_model=return_model,
        is_list_result=issubclass(return_model, ListResult),
        input_schema=MappingProxyType(input_schema),
        output_schema=MappingProxyType(output_schema),
    )


def build_tool_annotations(operation: Any) -> ToolAnnotations:
    """Generate standard MCP ToolAnnotations from a ReadOnly or WriteOperation policy."""
    kind = getattr(operation, "kind", None)
    if kind == "read":
        return ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        )
    if kind == "write":
        low_risk = bool(getattr(operation, "low_risk", False))
        return ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=not low_risk,
            idempotentHint=False,
            openWorldHint=False,
        )
    raise ValueError("Unsupported operation policy for ToolAnnotations")


def _matches_json_value(value: Any, annotation: Any) -> bool:
    tp = _unwrap_annotated(annotation)
    origin = get_origin(tp)

    if origin in (Union, types.UnionType):
        return any(_matches_json_value(value, branch) for branch in get_args(tp))

    if origin is Literal:
        allowed = get_args(tp)
        return any(type(value) is type(item) and value == item for item in allowed)

    if origin is None:
        if tp is type(None):
            return value is None
        if tp is bool:
            return type(value) is bool
        if tp is int:
            return type(value) is int
        if tp is float:
            return (type(value) in (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
        if tp is str:
            return type(value) is str
        if tp in (datetime, date, time, UUID):
            return type(value) is str
        if tp is Decimal:
            if type(value) is str:
                return True
            return (type(value) in (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))
        if isinstance(tp, type) and issubclass(tp, Enum):
            if issubclass(tp, str):
                return type(value) is str
            if issubclass(tp, int):
                return type(value) is int
            return type(value) in (str, int)
        if _is_pydantic_model_type(tp):
            if not isinstance(value, Mapping):
                return False
            fields = tp.model_fields
            for k, v in value.items():
                if type(k) is not str or k not in fields:
                    return False
                if not _matches_json_value(v, fields[k].annotation):
                    return False
            return True
        return False

    if origin in _SEQUENCE_ORIGINS:
        if type(value) is not list:
            return False
        elem_type = get_args(tp)[0]
        return all(_matches_json_value(item, elem_type) for item in value)

    if origin is tuple:
        if type(value) is not list:
            return False
        args = get_args(tp)
        if len(args) == 2 and args[1] is Ellipsis:
            return all(_matches_json_value(item, args[0]) for item in value)
        if len(value) != len(args):
            return False
        return all(_matches_json_value(item, item_tp) for item, item_tp in zip(value, args, strict=True))

    return False


def _safe_invalid_message(fields: Sequence[str], *, reason: str) -> str:
    unique = tuple(dict.fromkeys(fields))
    if unique:
        return f"参数校验失败（{reason}），涉及字段：{', '.join(unique)}。"
    return f"参数校验失败（{reason}）。"


def validate_and_bind_arguments(
    raw_arguments: Any,
    contract: InspectedToolContract,
) -> dict[str, Any]:
    """Strictly validate raw JSON arguments before Pydantic coercion without echoing untrusted values."""
    declared = contract.param_names
    if raw_arguments is None:
        raw_map: Mapping[str, Any] = {}
    elif not isinstance(raw_arguments, Mapping):
        raise InputValidationError(
            _safe_invalid_message((), reason="参数必须为 JSON 对象"),
            declared_fields=declared,
        )
    else:
        raw_map = raw_arguments

    for key in raw_map:
        if type(key) is not str or key not in contract.param_types:
            raise InputValidationError(
                _safe_invalid_message(declared, reason="包含未声明参数字段"),
                declared_fields=declared,
            )

    bad_fields: list[str] = []
    for key, value in raw_map.items():
        if not _matches_json_value(value, contract.param_types[key]):
            bad_fields.append(key)
    if bad_fields:
        raise InputValidationError(
            _safe_invalid_message(bad_fields, reason="参数类型不匹配"),
            declared_fields=declared,
        )

    try:
        validated = contract.input_model.model_validate(dict(raw_map))
    except ValidationError as exc:
        err_fields: list[str] = []
        for err in exc.errors():
            loc = err.get("loc")
            if loc and isinstance(loc[0], str) and loc[0] in contract.param_types:
                err_fields.append(loc[0])
        raise InputValidationError(
            _safe_invalid_message(err_fields or declared, reason="参数约束校验失败"),
            declared_fields=declared,
        ) from None

    return {name: getattr(validated, name) for name in declared}


__all__ = [
    "InputValidationError",
    "InspectedToolContract",
    "build_tool_annotations",
    "inspect_tool_contract",
    "validate_and_bind_arguments",
    "validate_strict_return_model",
]
