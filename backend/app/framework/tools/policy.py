import json
import logging
import re
from collections import Counter
from dataclasses import dataclass

from mcp.types import Tool
from jsonschema.protocols import Validator
from referencing.exceptions import Unresolvable
from jsonschema import SchemaError, validators
from referencing import Registry
from referencing.jsonschema import specification_with

from .mcp_transport import contracts_match
from .nacos import Binding, Endpoint

logger = logging.getLogger(__name__)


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


@dataclass
class Target:
    binding: Binding
    endpoint: Endpoint
    definition: Tool
    validator: Validator
    watch: object

    def matches(self, binding, endpoint):
        schema = endpoint.schemas.get(self.definition.name)
        return (self.binding.version == binding.version
                and self.binding.same_credentials(binding)
                and self.endpoint.url == endpoint.url
                and self.endpoint.transport == endpoint.transport
                and self.endpoint.headers == endpoint.headers
                and schema is not None and contracts_match(self.definition.input_schema, schema))

    @property
    def model_allowed(self):
        return self.binding.model_tools is None or self.definition.name in self.binding.model_tools


def match(state, endpoint, listed):
    binding = state.binding
    service = binding.name
    targets = {}
    counts = Counter(tool.name for tool in listed)
    for tool in listed:
        schema = endpoint.schemas.get(tool.name)
        if schema is not None and binding.tools is not None and tool.name not in binding.tools:
            continue
        try:
            if schema is None or counts[tool.name] != 1:
                raise ValueError
            validator = checked_validator(schema)
            if not contracts_match(schema, tool.input_schema):
                raise ValueError
            targets[tool.name] = Target(binding, endpoint, tool, validator, state.watch)
        except (SchemaError, TypeError, ValueError, Unresolvable, AttributeError):
            logger.warning("MCP contract mismatch service=%s version=%s tool=%s", service, binding.version, tool.name)
    expected = set(endpoint.schemas) if binding.tools is None else binding.tools
    for name in sorted(expected - counts.keys()):
        logger.warning("MCP tool missing service=%s version=%s tool=%s", service, binding.version, name)
    return targets


def authorized(catalog, target, source):
    name = target.definition.name
    state = catalog.services.get(target.binding.name)
    current = state.targets.get(name) if state else None
    if (catalog.closed or current is None or state.endpoint is None or current.watch is not target.watch
            or not target.matches(state.binding, current.endpoint)):
        return False
    if source == "business":
        return True
    candidates = [other.targets[name] for other in catalog.services.values()
                  if name in other.targets and other.targets[name].model_allowed]
    return len(candidates) == 1 and candidates[0] is current


def model_targets(models, local, unavailable):
    remote = {}
    for name, candidates in models.items():
        if len(candidates) == 1 and name not in local and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", name):
            remote[name] = candidates[0]
        else:
            origins = [c.binding.name for c in candidates]
            if name in local:
                origins.append("local")
            logger.warning("MCP model name unavailable tool=%s services=%s", name, origins)
            unavailable.append(name)
    return remote


def valid_arguments(target, arguments):
    try:
        json.dumps(arguments, allow_nan=False)
        return isinstance(arguments, dict) and target.validator.is_valid(arguments)
    except (TypeError, ValueError, Unresolvable):
        return False
