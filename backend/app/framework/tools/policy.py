import json
import logging
import re
from collections import Counter
from dataclasses import dataclass, field, replace

from mcp.types import Tool
from jsonschema.protocols import Validator
from referencing.exceptions import Unresolvable
from jsonschema import SchemaError

from .diagnostics import catalog_log
from .mcp_transport import contracts_match
from .nacos import Binding, Endpoint
from .schema import checked_validator

logger = logging.getLogger(__name__)


@dataclass
class Target:
    binding: Binding
    endpoint: Endpoint
    definition: Tool
    validator: Validator
    watch: object
    generation: object = field(default_factory=object, repr=False)

    def matches(self, binding, endpoint):
        if receipt := self.endpoint.receipt_tool:
            if not contracts_match(self.endpoint.schemas[receipt], endpoint.schemas.get(receipt)):
                return False
        schema = endpoint.schemas.get(self.definition.name)
        return (self.binding.version == binding.version
                and self.binding.policy_version(self.definition.name) == binding.policy_version(self.definition.name)
                and self.binding.same_credentials(binding)
                and self.endpoint.url == endpoint.url
                and self.endpoint.transport == endpoint.transport
                and self.endpoint.headers == endpoint.headers
                and schema is not None and contracts_match(self.definition.input_schema, schema))

    @property
    def model_allowed(self):
        return self.binding.model_tools is None or self.definition.name in self.binding.model_tools


def accepts_receipt(target):
    if target is None:
        return False
    schema = target.definition.input_schema
    operation_id = schema.get("properties", {}).get("operation_id")
    # The operation store issues UUID hex strings; a permissive empty schema is not a receipt contract.
    return (schema.get("type") == "object" and schema.get("required") == ["operation_id"]
            and isinstance(operation_id, dict) and operation_id.get("type") == "string"
            and valid_arguments(target, {"operation_id": "210f4d1a254341b99ec37ff8d425b520"}))


def match(state, endpoint, listed):
    binding = state.binding
    warnings = set()
    targets = {}
    counts = Counter(tool.name for tool in listed)
    for tool in listed:
        schema = endpoint.schemas.get(tool.name)
        if schema is None:
            warnings.add("unregistered_tool")
            continue
        if tool.name in binding.invalid_policies or binding.tools is not None and tool.name not in binding.tools:
            continue
        try:
            if counts[tool.name] != 1:
                raise ValueError
            validator = checked_validator(schema)
            if not contracts_match(schema, tool.input_schema):
                raise ValueError
            targets[tool.name] = Target(binding, endpoint, tool, validator, state.watch)
        except (SchemaError, TypeError, ValueError, Unresolvable, AttributeError):
            warnings.add("contract_mismatch")
    for name, ref in binding.policies.items():
        if name not in targets or not ref.write_contract:
            continue
        if accepts_receipt(targets.get(ref.receipt_tool)):
            targets[name].endpoint = replace(endpoint, receipt_tool=ref.receipt_tool)
        else:
            del targets[name]
            warnings.add("missing_receipt_contract")
    expected = set(endpoint.schemas) if binding.tools is None else binding.tools
    if expected - counts.keys():
        warnings.add("missing_tool")
    for reason in sorted(warnings):
        catalog_log(logger, binding.source, reason)
    return targets


def authorized(catalog, target, source):
    name = target.definition.name
    state = catalog.services.get(target.binding.name)
    current = state.targets.get(name) if state else None
    if (catalog.closed or current is None or state.endpoint is None or current.watch is not target.watch
            or current.generation is not target.generation
            or not target.matches(state.binding, current.endpoint)
            or catalog.allow_tool is not None and not catalog.allow_tool(state.binding, name)):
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
            for source in {candidate.binding.source for candidate in candidates}:
                catalog_log(logger, source, "model_name_unavailable")
            unavailable.append(name)
    return remote


def valid_arguments(target, arguments):
    try:
        json.dumps(arguments, allow_nan=False)
        return isinstance(arguments, dict) and target.validator.is_valid(arguments)
    except (TypeError, ValueError, Unresolvable):
        return False
