from typing import Annotated

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

from ..runtime.content import tool_identity


Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16000)]


class KnowledgeTrial(BaseModel, strict=True, extra="forbid"):
    query: Question
    libraries: list[str] | None = None

    @field_validator("libraries")
    @classmethod
    def selected(cls, value):
        if value is None:
            raise ValueError("libraries must be a list when supplied")
        return value


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    input: Question
    session_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)] | None = None
    output_type: Annotated[str, StringConstraints(min_length=1)] | None = None

    @field_validator("session_id")
    @classmethod
    def non_null(cls, value):
        if value is None:
            raise ValueError("session_id must be a non-empty string when supplied")
        return value

    @field_validator("output_type")
    @classmethod
    def valid_output_type(cls, value):
        if value is None or not value.strip():
            raise ValueError("output_type must be a non-empty string when supplied")
        return value


def public_run(run):
    fields = ("run_id", "session_id", "input", "answer", "status", "error", "base_run_id", "retry_of_run_id",
              "original_run_id", "output_type", "structured_output", "citations")
    result = {field: run[field] for field in fields}
    if run.get("error_code") in ("access_revoked", "access_unavailable"):
        result["error_code"] = run["error_code"]
    result["tools"] = [
        {**tool_identity(tool), **{field: tool.get(field) for field in (
            "reply_id", "tool_call_id", "status", "output", "output_status")}}
        for tool in run["tools"]
    ]
    return result
