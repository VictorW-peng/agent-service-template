"""Compile and validate the output types registered by a business application."""
import types
from types import MappingProxyType
from typing import Annotated, Any, TypeVar, Union, get_args, get_origin

from pydantic import BaseModel, TypeAdapter, ValidationError

from .extensions import OutputType
from .runtime.errors import valid_public_text

RESERVED_ROOT_FIELDS = ("_agent_state", "self")


def compile_output_types(declarations):
    """Return a read-only name index in declaration order, or fail startup."""
    registry = {}
    for index, declaration in enumerate(declarations):
        path = f"app.business.application.output_types[{index}]"
        if not isinstance(declaration, OutputType):
            raise ValueError(f"{path} must be an OutputType")
        name, description = declaration.name, declaration.description
        if (not isinstance(name, str) or not valid_public_text(name)
                or name != name.strip()):
            raise ValueError(f"{path}.name must be non-empty text without surrounding whitespace")
        if name in registry:
            raise ValueError(f"{path}.name duplicates the output type {name!r}")
        if not isinstance(description, str) or not valid_public_text(description):
            raise ValueError(f"{path}.description must be non-empty text")
        validate_output_schema(declaration.schema, f"{path}.schema")
        registry[name] = declaration
    return MappingProxyType(registry)


def validate_output_schema(schema, path):
    """Require a strict, closed Pydantic object model throughout its nested models."""
    if not (isinstance(schema, type) and issubclass(schema, BaseModel)) or schema is BaseModel:
        raise ValueError(f"{path} must be a Pydantic BaseModel subclass")
    try:
        contract = schema.model_json_schema()
    except Exception:
        raise ValueError(f"{path} cannot produce an object JSON schema") from None
    if not isinstance(contract, dict):
        raise ValueError(f"{path} must describe a JSON object")
    root = contract
    if root.get("type") != "object" and isinstance(root.get("$ref"), str):
        root = contract.get("$defs", {}).get(root["$ref"].removeprefix("#/$defs/"))
    if not isinstance(root, dict) or root.get("type") != "object":
        raise ValueError(f"{path} must describe a JSON object")
    properties = root.get("properties") or {}
    for reserved in RESERVED_ROOT_FIELDS:
        if reserved in properties:
            raise ValueError(f"{path}.{reserved} cannot declare the reserved field {reserved}")
    _check_model(schema, path, set())


def _check_model(model, path, seen):
    if model in seen:
        return
    seen.add(model)
    if model.model_config.get("strict") is not True:
        raise ValueError(f"{path}: {model.__name__} must set model_config strict=True")
    if model.model_config.get("extra") != "forbid":
        raise ValueError(f"{path}: {model.__name__} must set model_config extra='forbid'")
    for name, field in model.model_fields.items():
        field_path = f"{path}.{name}"
        _check_strict_metadata(field.metadata, field_path)
        _check_annotation(field.annotation, field_path, seen)
        if not field.is_required():
            _check_default(field, field_path)


def _check_default(field, path):
    if field.default_factory is not None:
        if getattr(field, "default_factory_takes_validated_data", False):
            return
        try:
            value = field.get_default(call_default_factory=True)
        except Exception:
            raise ValueError(f"{path}: default factory must return a value satisfying the field declaration") from None
    else:
        value = field.default
    annotation = field.annotation
    if field.metadata:
        annotation = Annotated[(annotation, *field.metadata)]
    try:
        TypeAdapter(annotation).validate_python(value, strict=True)
    except ValidationError as exc:
        detail = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or 'value'}: {error['msg']}"
            for error in exc.errors())
        raise ValueError(f"{path}: default value does not satisfy the field declaration ({detail})") from None
    except Exception:
        raise ValueError(f"{path}: default value cannot be validated against the field declaration") from None


def _check_annotation(annotation, path, seen):
    if annotation is None or annotation is Any or annotation is type(None):
        return
    origin = get_origin(annotation)
    if origin is Annotated:
        args = get_args(annotation)
        if args:
            _check_annotation(args[0], path, seen)
            _check_strict_metadata(args[1:], path)
        return
    if origin is Union or origin is types.UnionType:
        for arg in get_args(annotation):
            _check_annotation(arg, path, seen)
        return
    if isinstance(annotation, TypeVar):
        if annotation.__bound__ is not None:
            _check_annotation(annotation.__bound__, path, seen)
        for constraint in annotation.__constraints__:
            _check_annotation(constraint, path, seen)
        return
    if origin is not None:
        if isinstance(origin, type) and issubclass(origin, BaseModel):
            _check_model(origin, path, seen)
        for arg in get_args(annotation):
            _check_annotation(arg, path, seen)
        return
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        _check_model(annotation, path, seen)


def _check_strict_metadata(metadata, path):
    for item in metadata:
        if getattr(item, "strict", None) is False:
            raise ValueError(f"{path} must not explicitly relax strict validation")
