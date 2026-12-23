"""Compile immutable application policies separately from run-time authorization."""
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from inspect import isfunction
from types import MappingProxyType

from ..extensions import (
    ConfirmationSigner, ReadOnly, RequireConfirmation, SkillScripts, ToolAdapterSet, ToolKey, ToolResultRule, WriteOperation,
    validate_result_rule,
)
from ..tools.declarations import valid_text
from ..tools.diagnostics import catalog_log
from .confirmation_signer import standard_signer
from .skills.catalog import Package, valid_script_name
from .skills.package import valid_segment

logger = logging.getLogger(__name__)


def ready(operation, source, *, binding=None):
    if operation is not None:
        return True
    catalog_log(logger, source, "missing_operation", binding=binding, status="disabled")
    return False


@dataclass(frozen=True)
class BoundScript:
    package: Package
    operation: ReadOnly | WriteOperation
    result: ToolResultRule | None


@dataclass(frozen=True)
class Policies:
    local: Mapping[Callable, ReadOnly | WriteOperation | None]
    operations: Mapping[str, ReadOnly | WriteOperation]
    results: Mapping[str, ToolResultRule]
    requirements: Mapping[ToolKey, RequireConfirmation]
    signer: ConfirmationSigner | None = field(repr=False)

    def local_allowed(self, function):
        return ready(self.for_local(function), "direct" if hasattr(function, "__direct_tool__") else "local")

    def bind(self, tools):
        # Preserve source collisions already resolved by RunTools.
        tools.local_tools = {name: fn for name, fn in tools.local_tools.items() if self.local_allowed(fn)}

    def validate_ref(self, ref):
        if ref.operation is not None and ref.operation not in self.operations:
            raise ValueError("unregistered operation alias")
        if ref.result is not None and ref.result not in self.results:
            raise ValueError("unregistered result alias")
        return self.operations.get(ref.operation)

    def validate_script(self, name, script, ref):
        operation = self.tighten(self.validate_ref(ref), SkillScripts(name=name))
        if script is not None:
            return self.tighten(operation, SkillScripts(name=name, script=script))
        return operation

    def validate_script_requirements(self, packages):
        for position, target in enumerate(self.requirements):
            if isinstance(target, SkillScripts) and target.script is not None and target.name in packages:
                default, scripts = packages[target.name]
                try:
                    self.validate_script(target.name, target.script, scripts.get(target.script, default))
                except ValueError as exc:
                    raise ValueError(f"require_confirmation[{position}]: {exc}") from None

    def bind_scripts(self, skills):
        # Only exact names from the run-local copy may resolve a script exception.
        scripts = {}
        for name, package in skills.packages.items():
            if not package.allow_scripts:
                continue
            root = package.root / "scripts"
            for path in root.rglob("*.py"):
                script = path.relative_to(root).as_posix()
                ref = package.policy_for(script)
                try:
                    operation = self.validate_script(name, script, ref)
                except ValueError:
                    # A revised package default may no longer satisfy a script-specific requirement.
                    catalog_log(logger, "skill", "invalid_policy", status="disabled")
                    continue
                if path.is_file() and ready(operation, "skill"):
                    scripts[name, script] = BoundScript(package, operation, self.results.get(ref.result))
        return MappingProxyType(scripts)

    def validate_remote(self, binding, name, ref):
        operation = self.validate_ref(ref)
        if isinstance(operation, ReadOnly) and any((ref.write_contract, ref.audience, ref.receipt_tool)):
            raise ValueError("write contract conflicts with read operation")
        return self.tighten(operation, (binding.name, name))

    def allow_tool(self, binding, name):
        ref = binding.policies.get(name)
        operation = self.validate_remote(binding, name, ref) if ref else None
        if isinstance(operation, WriteOperation):
            rule = binding.policies.get(ref.receipt_tool)
            receipt = self.validate_remote(binding, ref.receipt_tool, rule) if rule else None
            # A receipt runs inside the write permit. A serial read would require a nested permit.
            if not (ref.write_contract == "mcp-05" and ref.audience
                    and isinstance(receipt, ReadOnly) and receipt.confirmation == "direct" and receipt.recheck is None
                    and (binding.tools is None or ref.receipt_tool in binding.tools)):
                catalog_log(logger, binding.source, "missing_write_contract", binding=binding, status="disabled")
                return False
            if operation.confirmation == "confirm" and self.signer is None:
                catalog_log(logger, binding.source, "missing_confirmation_signer", binding=binding, status="disabled")
                return False
        return ready(operation, binding.source, binding=binding)

    def result_for_target(self, target):
        ref = target.binding.policies.get(target.definition.name)
        return self.results.get(ref.result) if ref else None

    def validate_bindings(self, bindings):
        for index, binding in enumerate(bindings, 1):
            for position, (name, ref) in enumerate(binding.policies.items(), 1):
                try:
                    self.validate_remote(binding, name, ref)
                except ValueError as exc:
                    raise ValueError(f"service entry {index}: policies entry {position}: {exc}") from None

    def install(self, catalog):
        # A caller-provided catalog may already have read its initial bindings.
        if catalog.allow_tool != self.allow_tool:
            self.validate_bindings(state.binding for state in catalog.services.values())
        catalog.allow_tool = self.allow_tool
        catalog.validate_policy = self.validate_remote

    def for_local(self, function):
        # Business-only direct functions are intentionally absent from local_tools.
        operation = self.local[function] if function in self.local else declared_operation(function)
        return self.tighten(operation, function)

    def tighten(self, operation, target):
        if operation and (required := self.requirements.get(target)):
            describe = required.describe if required.describe is not None else operation.describe
            return replace(operation, confirmation="confirm", describe=describe)
        return operation


def declared_operation(function):
    declaration = getattr(function, "__tool_policy__", None)
    return declaration.operation if declaration and declaration.function is function else None


def valid_target(business, target):
    if isinstance(target, SkillScripts):
        return valid_segment(target.name) and (target.script is None or valid_script_name(target.script))
    if isinstance(target, tuple):
        return len(target) == 2 and all(valid_text(part) for part in target)
    return isfunction(target) and (target in business.local_tools or hasattr(target, "__direct_tool__"))


def compile_policies(business):
    operations, results, requirements = {}, {}, {}
    if not isinstance(business.tool_adapters, tuple):
        raise ValueError("tool_adapters must be a tuple")
    for index, adapter in enumerate(business.tool_adapters):
        where = f"tool_adapters[{index}]"
        if not isinstance(adapter, ToolAdapterSet):
            raise ValueError(f"{where} must be a ToolAdapterSet")
        for group, table in (("operations", operations), ("results", results)):
            for position, (name, rule) in enumerate(getattr(adapter, group).items()):
                label = f"{where}.{group}[{position}]"
                if not valid_text(name) or name in table:
                    raise ValueError(f"{label}: invalid or duplicate alias")
                if group == "results":
                    validate_result_rule(rule, label)
                elif type(rule) not in (ReadOnly, WriteOperation):
                    raise ValueError(f"{label}: invalid operation")
                table[name] = rule
    if not isinstance(business.require_confirmation, tuple):
        raise ValueError("require_confirmation must be a tuple")
    for index, item in enumerate(business.require_confirmation):
        if (not isinstance(item, RequireConfirmation) or not valid_target(business, item.target)
                or item.target in requirements):
            raise ValueError(f"require_confirmation[{index}]: invalid or duplicate declaration")
        requirements[item.target] = item
    local = {fn: declared_operation(fn) for fn in business.local_tools}
    signer = business.confirmation_signer
    policies = Policies(MappingProxyType(local), MappingProxyType(operations), MappingProxyType(results),
                        MappingProxyType(requirements), standard_signer() if signer is None else signer)
    for target in requirements:
        if callable(target):
            policies.for_local(target)
    return policies
