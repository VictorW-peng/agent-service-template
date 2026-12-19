"""Compile and validate the output types registered by a business application."""
import sys
import typing
import types
from types import MappingProxyType
from typing import Annotated, Any, ForwardRef, TypeAliasType, TypeVar, Union, get_args, get_origin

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
        _check_annotation(field.annotation, field_path, seen, model)
        if not field.is_required():
            _check_default(field, field_path, model)


def _check_default(field, path, model):
    if field.default_factory is not None:
        if getattr(field, "default_factory_takes_validated_data", False):
            # The factory receives values that only exist at validation time.
            # Pydantic validates its result only when the model or the field
            # explicitly asks for defaults to be validated; otherwise the
            # declared constraints cannot be guaranteed.
            validates_default = getattr(field, "validate_default", None)
            if validates_default is None:
                validates_default = model.model_config.get("validate_default") is True
            if not validates_default:
                raise ValueError(
                    f"{path}: default factory depends on validated data; set validate_default=True")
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


def _check_annotation(annotation, path, seen, owner=None):
    if annotation is None or annotation is Any or annotation is type(None):
        return
    if isinstance(annotation, (str, ForwardRef)):
        annotation = _evaluate_annotation(annotation, owner)
        if isinstance(annotation, (str, ForwardRef)):
            return
    if _is_type_alias(annotation):
        if annotation in seen:
            return
        seen.add(annotation)
        _check_annotation(annotation.__value__, path, seen, owner)
        return
    origin = get_origin(annotation)
    if origin is Annotated:
        args = get_args(annotation)
        if args:
            _check_annotation(args[0], path, seen, owner)
            _check_strict_metadata(args[1:], path)
        return
    if origin is Union or origin is types.UnionType:
        for arg in get_args(annotation):
            _check_annotation(arg, path, seen, owner)
        return
    if isinstance(annotation, TypeVar):
        if annotation.__bound__ is not None:
            _check_annotation(annotation.__bound__, path, seen, owner)
        for constraint in annotation.__constraints__:
            _check_annotation(constraint, path, seen, owner)
        return
    if origin is not None and _is_type_alias(origin):
        if origin not in seen:
            seen.add(origin)
            _check_annotation(origin.__value__, path, seen, owner)
        for arg in get_args(annotation):
            _check_annotation(arg, path, seen, owner)
        return
    if origin is not None:
        if isinstance(origin, type) and issubclass(origin, BaseModel):
            _check_model(origin, path, seen)
        for arg in get_args(annotation):
            _check_annotation(arg, path, seen, owner)
        return
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        _check_model(annotation, path, seen)


def _is_type_alias(annotation):
    """Whether annotation is a named (PEP 695) type alias, not a class."""
    return isinstance(annotation, TypeAliasType) or (
        type(annotation).__name__ == "TypeAliasType" and hasattr(annotation, "__value__"))


def _evaluate_annotation(annotation, owner):
    """Resolve a string annotation inside an alias with the model's namespaces."""
    if owner is None:
        return annotation
    namespace = {}
    module = sys.modules.get(getattr(owner, "__module__", None))
    if module is not None:
        namespace.update(vars(module))
    for key, value in (getattr(owner, "__pydantic_parent_namespace__", None) or {}).items():
        if type(value).__name__ == "_PydanticWeakRef":
            value = value()
        if value is not None:
            namespace[key] = value
    reference = ForwardRef(annotation) if isinstance(annotation, str) else annotation
    evaluate = getattr(typing, "_eval_type", None)
    if evaluate is None:
        return annotation
    try:
        return evaluate(reference, namespace, namespace, ())
    except Exception:
        return annotation


def _check_strict_metadata(metadata, path):
    for item in metadata:
        if getattr(item, "strict", None) is False:
            raise ValueError(f"{path} must not explicitly relax strict validation")
