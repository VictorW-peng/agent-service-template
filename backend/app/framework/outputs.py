"""Compile and validate the output types registered by a business application."""
import sys
from types import MappingProxyType
from typing import Annotated, ForwardRef, Literal, TypeAliasType, get_args, get_origin

from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic.fields import FieldInfo
from pydantic_core import SchemaValidator, core_schema

from .extensions import OutputType
from .retention import validate as validate_retention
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
        if declaration.retain:
            validate_retention(declaration.retain, declaration.schema.model_json_schema(mode='serialization'))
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
    _check_validation_schema(schema.__pydantic_core_schema__, path)


def _check_validation_schema(root, path):
    """Follow Pydantic's resolved validation graph, including recursive aliases."""
    definitions = {}
    seen = set()

    def visit(node, field_path, validate_default):
        kind = node["type"]
        if "config" in node:
            validate_default = node["config"].get("validate_default", False)
        key = id(node), validate_default
        if key in seen:
            return
        seen.add(key)
        if kind == "definitions":
            definitions.update((item["ref"], item) for item in node["definitions"])
        elif kind == "definition-ref":
            visit(definitions[node["schema_ref"]], field_path, validate_default)
            return
        elif kind == "model":
            _check_model(node["cls"], field_path)
        elif kind == "typed-dict":
            _check_typed_dict(node, field_path, definitions)
        elif kind == "default" and "default_factory" in node:
            # Startup samples cannot guarantee the next value. This also covers
            # factories in TypedDict fields, which are absent from model_fields.
            if not node.get("validate_default", validate_default):
                raise ValueError(f"{field_path}: default factory requires validate_default=True")
        # Mapping and discriminated unions have implicit strict=False in
        # Pydantic 2.14. Check their explicit overrides on the declaration.
        if kind not in ("dict", "tagged-union") and node.get("strict") is False:
            raise ValueError(f"{field_path} must not explicitly relax strict validation")
        for child, child_path in _validation_children(node, field_path):
            visit(child, child_path, validate_default)

    visit(root, path, False)


def _check_typed_dict(node, path, definitions):
    # Pydantic resolves inherited settings here. A local config can replace them.
    config = node.get("config", {})
    if config.get("strict") is not True:
        raise ValueError(f"{path}: TypedDict requires strict=True")
    if node.get("extra_behavior", config.get("extra_fields_behavior")) != "forbid":
        raise ValueError(f"{path}: TypedDict requires extra='forbid'")

    # TypedDict has no model_fields. Validate each static default against the
    # resolved value schema, retaining references to shared types.
    for name, field in node["fields"].items():
        default_schema = field["schema"]
        if default_schema["type"] != "default" or "default" not in default_schema:
            continue
        value_schema = default_schema["schema"]
        if definitions:
            value_schema = core_schema.definitions_schema(value_schema, list(definitions.values()))
        try:
            SchemaValidator(value_schema, config).validate_python(default_schema["default"], strict=True)
        except ValidationError:
            raise ValueError(f"{path}.{name}: default value does not satisfy the field declaration") from None


def _validation_children(node, path):
    """Exclude literal values, defaults, JSON metadata and serializers."""
    fields = node.get("fields")
    if isinstance(fields, dict):
        for name, field in fields.items():
            yield field, f"{path}.{name}"
    elif node["type"] in ("dataclass-args", "named-tuple"):
        for field in fields:
            yield field, f"{path}.{field['name']}"
    choices = node.get("choices", ())
    for choice in choices.values() if isinstance(choices, dict) else choices:
        yield choice[0] if isinstance(choice, tuple) else choice, path
    for key in ("schema", "items_schema", "keys_schema", "values_schema", "steps",
                "python_schema", "strict_schema", "extras_schema"):
        child = node.get(key)
        if isinstance(child, list):
            for item in child:
                yield item, path
        elif child is not None:
            yield child, path


def _relaxes_strict(annotation, seen, namespace=None):
    """Read explicit constraints without evaluating annotation expressions."""
    if isinstance(annotation, ForwardRef):
        annotation = annotation.__forward_arg__
    if isinstance(annotation, str):
        annotation = namespace.get(annotation) if namespace else None
    if id(annotation) in seen:
        return False
    seen.add(id(annotation))
    if isinstance(annotation, TypeAliasType):
        module = sys.modules.get(annotation.__module__)
        return _relaxes_strict(annotation.__value__, seen, vars(module) if module else None)
    origin = get_origin(annotation)
    if origin is Literal:
        return False
    args = get_args(annotation)
    if origin is Annotated:
        annotation, *metadata = args
        for item in metadata:
            constraints = item.metadata if isinstance(item, FieldInfo) else (item,)
            if any(getattr(c, "strict", None) is False for c in constraints):
                return True
        return _relaxes_strict(annotation, seen, namespace)
    if isinstance(origin, TypeAliasType) and _relaxes_strict(origin, seen):
        return True
    return any(_relaxes_strict(arg, seen, namespace) for arg in args)


def _check_model(model, path):
    if model.model_config.get("strict") is not True:
        raise ValueError(f"{path}: {model.__name__} must set model_config strict=True")
    if model.model_config.get("extra") != "forbid":
        raise ValueError(f"{path}: {model.__name__} must set model_config extra='forbid'")
    for name, field in model.model_fields.items():
        field_path = f"{path}.{name}"
        if _relaxes_strict(field.rebuild_annotation(), set()):
            raise ValueError(f"{field_path} must not explicitly relax strict validation")
        if not field.is_required():
            _check_default(field, field_path)


def _check_default(field, path):
    if field.default_factory is not None:
        if field.default_factory_takes_validated_data:
            return
        try:
            value = field.get_default(call_default_factory=True)
        except Exception:
            raise ValueError(f"{path}: default factory must return a value satisfying the field declaration") from None
    else:
        value = field.default
    try:
        TypeAdapter(field.rebuild_annotation()).validate_python(value, strict=True)
    except ValidationError as exc:
        detail = "; ".join(
            f"{'.'.join(str(part) for part in error['loc']) or 'value'}: {error['msg']}"
            for error in exc.errors())
        raise ValueError(f"{path}: default value does not satisfy the field declaration ({detail})") from None
    except Exception:
        raise ValueError(f"{path}: default value cannot be validated against the field declaration") from None
