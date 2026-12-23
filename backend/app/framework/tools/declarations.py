"""Deployment references only. Resolving business aliases belongs to the application."""
from dataclasses import dataclass


@dataclass(frozen=True)
class PolicyRef:
    operation: str | None = None
    result: str | None = None
    write_contract: str | None = None
    audience: str | None = None
    receipt_tool: str | None = None


POLICY_FIELDS = {"policies", "issuer", "ttlSeconds"}
DEFAULT_ISSUER = "agent-service-template"
DEFAULT_TTL = 300


def valid_text(value):
    return isinstance(value, str) and value.isprintable() and bool(value) and value == value.strip()


def policy_ref(fields, *, mcp=False):
    allowed = {"operation", "result"}
    if mcp:
        allowed.update({"writeContract", "audience", "receiptTool"})
    if not isinstance(fields, dict) or fields.keys() - allowed:
        raise ValueError("invalid policy fields")
    for key, value in fields.items():
        if not valid_text(value) or key == "writeContract" and value != "mcp-05":
            raise ValueError(f"invalid {key}")
    return PolicyRef(fields.get("operation"), fields.get("result"), fields.get("writeContract"),
                     fields.get("audience"), fields.get("receiptTool"))


def service_policies(value, tools, errors=None):
    issuer = value.get("issuer", DEFAULT_ISSUER)
    ttl = value.get("ttlSeconds", DEFAULT_TTL)
    signing_error = None
    if not valid_text(issuer):
        signing_error = "issuer must be non-empty text"
    elif type(ttl) is not int or not 1 <= ttl <= 3600:
        signing_error = "ttlSeconds must be an integer from 1 to 3600"
    if signing_error:
        if errors is None:
            raise ValueError(signing_error)
        errors[None] = signing_error
        # Retain only references that do not depend on the invalid signing configuration.
        issuer, ttl = DEFAULT_ISSUER, DEFAULT_TTL
    declarations = value.get("policies", {})
    if not isinstance(declarations, dict):
        raise ValueError("policies must be an object")
    policies = {}
    for index, (name, fields) in enumerate(declarations.items(), 1):
        try:
            if not valid_text(name) or "*" in name or tools is not None and name not in tools:
                raise ValueError("expected an approved tool name")
            ref = policy_ref(fields, mcp=True)
            if signing_error and ref.write_contract:
                raise ValueError(signing_error)
            policies[name] = ref
        except ValueError as exc:
            reason = f"policies entry {index}: {exc}"
            if errors is None:
                raise ValueError(reason) from None
            errors[name] = reason
    return policies, issuer, ttl
