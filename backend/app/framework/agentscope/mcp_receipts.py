"""Reconcile an MCP-05 write through the service's separate receipt tool."""
from dataclasses import replace
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from ..runtime.contracts import WriteEvidence
from ..tools.policy import authorized, valid_arguments


class OperationReceipt(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: str
    execution_state: Literal["completed", "not_sent", "rejected", "unknown"]
    recorded_at: str
    public_message: str | None = None
    business_reference: str | None = None

    @field_validator("recorded_at")
    @classmethod
    def aware_timestamp(cls, value):
        if datetime.fromisoformat(value).utcoffset() is None:
            raise ValueError("recorded_at requires a timezone")
        return value


def receipt_evidence(result, operation_id) -> WriteEvidence | None:
    data = result.structured_content
    if result.is_error or not isinstance(data, dict) or data.get("found") is not True:
        return None
    try:
        receipt = OperationReceipt.model_validate(data.get("receipt"))
    except ValueError:
        return None
    if receipt.operation_id != operation_id:
        return None
    return WriteEvidence(receipt.execution_state, "receipt", receipt.business_reference,
                         receipt.model_dump(exclude_unset=True))


async def lookup_receipt(attempt, target, row) -> WriteEvidence | None:
    """The caller has matched the stored source and rule to this write target."""
    tools = attempt.tools
    binding = target.binding
    name = binding.policies[target.definition.name].receipt_tool
    query = tools.targets.get((binding.name, name))
    operation_id = row["operation_id"]
    arguments = {"operation_id": operation_id}
    if (not row["last_invocation_id"] or query is None or query.binding != binding
            or not authorized(tools.catalog, target, "business") or not valid_arguments(query, arguments)):
        return None

    attempt.check_budget()
    invocation = tools.invocation(name, "business", "mcp", binding.name, binding.version or "-")
    invocation.operation_id = operation_id
    invocation.audit.ref = replace(invocation.audit.ref, operation_id=operation_id,
                                   related_invocation_id=row["last_invocation_id"])
    evidence = None

    def receipt_state(result):
        # Settle this read against the original handoff only after result authorization.
        nonlocal evidence
        evidence = receipt_evidence(result, operation_id)
        return evidence.state if evidence else None

    await tools._call(binding.name, name, arguments, "business", invocation=invocation, receipt_state=receipt_state)
    return evidence
