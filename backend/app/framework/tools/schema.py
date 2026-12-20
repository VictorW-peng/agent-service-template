from jsonschema import validators
from referencing import Registry
from referencing.jsonschema import specification_with


def checked_validator(schema):
    default = None if "$schema" in schema else validators.Draft202012Validator
    cls = validators.validator_for(schema, default=default)
    if cls is None:
        raise ValueError("Unknown JSON Schema dialect")
    cls.check_schema(schema)
    dialect = cls.META_SCHEMA.get("$id") or cls.META_SCHEMA["id"]
    resource = specification_with(dialect).create_resource(schema)
    registry = Registry()
    pending = [(resource, registry.resolver_with_root(resource))]
    while pending:
        part, resolver = pending.pop()
        if isinstance(part.contents, dict):
            for key in ("$ref", "$dynamicRef", "$recursiveRef"):
                if key in part.contents:
                    resolver.lookup(part.contents[key])
        pending.extend((child, resolver.in_subresource(child)) for child in part.subresources())
    return cls(schema, registry=registry, format_checker=cls.FORMAT_CHECKER)
