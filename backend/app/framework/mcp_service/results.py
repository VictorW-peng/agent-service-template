"""Success result processing, OutputPolicy invariant verification, truncation, and error envelopes."""
from __future__ import annotations

import copy
import json
from collections.abc import Callable, Mapping
from typing import Any

from jsonschema import Draft202012Validator
from mcp.types import CallToolResult, TextContent
from pydantic import BaseModel, ValidationError

from ..integrations import (
    ListResult,
    PageInfo,
    PublicErrorCode,
    QueryLimits,
    TruncationReason,
    UpstreamExecutionState,
)
from ..integrations.errors import UNKNOWN_RETRY_WARNING
from ..runtime.errors import valid_public_text
from .declarations import OutputContext, OutputPolicy

MAX_ERROR_TEXT_LENGTH = 300

DEFAULT_ERROR_MESSAGES: dict[PublicErrorCode, str] = {
    PublicErrorCode.UNAUTHENTICATED: "缺少或无效的调用方委托凭据。",
    PublicErrorCode.ACCESS_DENIED: "无权调用该工具或访问目标数据。",
    PublicErrorCode.INVALID_ARGUMENT: "工具输入参数无效。",
    PublicErrorCode.CONFIRMATION_REQUIRED: "该写入操作需要用户确认凭据。",
    PublicErrorCode.CONFIRMATION_INVALID: "写入确认凭据无效、已过期或已使用。",
    PublicErrorCode.OPERATION_CONFLICT: "操作标识与已有写入参数冲突。",
    PublicErrorCode.LIMIT_EXCEEDED: "请求或响应超过允许的限制。",
    PublicErrorCode.CONCURRENCY_EXCEEDED: "当前并发繁忙，请稍后重试。",
    PublicErrorCode.DEPENDENCY_TIMEOUT: "上游依赖调用超时。",
    PublicErrorCode.DEPENDENCY_UNAVAILABLE: "上游依赖暂不可用。",
    PublicErrorCode.DEPENDENCY_REJECTED: "上游依赖拒绝了本次请求。",
    PublicErrorCode.DEPENDENCY_INVALID_RESPONSE: "上游依赖返回了无法解析的响应。",
    PublicErrorCode.OUTPUT_TOO_LARGE: "工具返回数据超过允许的最大字节限制。",
    PublicErrorCode.BUSINESS_ERROR: "业务规则校验未通过。",
    PublicErrorCode.INTERNAL_ERROR: "服务内部处理失败。",
}


def _safe_error_text(
    code: PublicErrorCode,
    message: str | None,
    *,
    execution_state: UpstreamExecutionState,
) -> str:
    base = message.strip() if valid_public_text(message) else DEFAULT_ERROR_MESSAGES[code]
    if execution_state is UpstreamExecutionState.UNKNOWN and UNKNOWN_RETRY_WARNING not in base:
        for suffix in ("，执行结果未知。", "。执行结果未知。", "，执行结果未知", "。执行结果未知", "执行结果未知。", "执行结果未知"):
            if base.endswith(suffix):
                trimmed = base[: -len(suffix)].rstrip()
                if trimmed:
                    base = f"{trimmed}，" if suffix.startswith("，") else f"{trimmed}。"
                else:
                    base = ""
                break
        if not base:
            return UNKNOWN_RETRY_WARNING[:MAX_ERROR_TEXT_LENGTH]
        sep = "" if base.endswith(("。", "！", "？", "，", ".", "!", "?", ",")) else "。"
        budget = MAX_ERROR_TEXT_LENGTH - len(sep) - len(UNKNOWN_RETRY_WARNING)
        if budget <= 0:
            return UNKNOWN_RETRY_WARNING[:MAX_ERROR_TEXT_LENGTH]
        if len(base) > budget:
            base = base[:budget].rstrip()
            sep = "" if base.endswith(("。", "！", "？", "，", ".", "!", "?", ",")) else "。"
            if len(base) + len(sep) + len(UNKNOWN_RETRY_WARNING) > MAX_ERROR_TEXT_LENGTH:
                base = base[: MAX_ERROR_TEXT_LENGTH - len(sep) - len(UNKNOWN_RETRY_WARNING)]
        return f"{base}{sep}{UNKNOWN_RETRY_WARNING}"
    if len(base) <= MAX_ERROR_TEXT_LENGTH:
        return base
    return base[:MAX_ERROR_TEXT_LENGTH]


def build_error_result(
    *,
    code: PublicErrorCode,
    execution_state: UpstreamExecutionState,
    request_id: str,
    message: str | None = None,
    business_code: str | None = None,
) -> CallToolResult:
    """Build the standard MCP native error envelope carrying _meta['app/tool_error']."""
    text = _safe_error_text(code, message, execution_state=execution_state)
    return CallToolResult(
        content=[TextContent(type="text", text=text)],
        structured_content=None,
        is_error=True,
        meta={
            "app/tool_error": {
                "code": code.value,
                "execution_state": execution_state.value,
                "request_id": request_id,
                "business_code": business_code,
            }
        },
    )


def measure_call_tool_result_bytes(result: CallToolResult) -> int:
    """Measure the compact UTF-8 wire JSON byte size of a CallToolResult (preserving explicit nulls)."""
    payload = result.model_dump(mode="json", by_alias=True, exclude_none=True)
    # Ensure structuredContent keeps explicit null field values and _meta is included when present.
    if result.structured_content is not None:
        payload["structuredContent"] = result.structured_content
    if result.meta is not None:
        payload["_meta"] = result.meta
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return len(encoded)


def _is_narrowed_value(original: Any, candidate: Any) -> bool:
    """Verify candidate only narrows optional values to None without modifying, reordering, or adding data."""
    if candidate is None:
        return True
    if original is None:
        return False
    if isinstance(original, BaseModel) and isinstance(candidate, BaseModel):
        if type(candidate) is not type(original):
            return False
        for field_name in type(original).model_fields:
            if not _is_narrowed_value(getattr(original, field_name), getattr(candidate, field_name)):
                return False
        return True
    if isinstance(original, list) and isinstance(candidate, list):
        if len(original) != len(candidate):
            return False
        return all(_is_narrowed_value(o, c) for o, c in zip(original, candidate, strict=True))
    if isinstance(original, tuple) and isinstance(candidate, tuple):
        if len(original) != len(candidate):
            return False
        return all(_is_narrowed_value(o, c) for o, c in zip(original, candidate, strict=True))
    return type(original) is type(candidate) and original == candidate


def _verify_output_policy_invariants(original: BaseModel, narrowed: BaseModel) -> bool:
    if type(narrowed) is not type(original):
        return False
    if getattr(narrowed, "result_meta", None) != getattr(original, "result_meta", None):
        return False
    if isinstance(original, ListResult):
        assert isinstance(narrowed, ListResult)
        if (
            len(narrowed.items) != len(original.items)
            or narrowed.count != original.count
            or narrowed.total != original.total
            or narrowed.truncated != original.truncated
            or narrowed.truncation_reason != original.truncation_reason
            or narrowed.page_info != original.page_info
        ):
            return False
    return _is_narrowed_value(original, narrowed)


def _to_structured_call_result(model: BaseModel) -> CallToolResult:
    return CallToolResult(
        content=[],
        structured_content=model.model_dump(mode="json"),
        is_error=False,
    )


def _validate_model_instance(
    value: Any,
    *,
    expected_model: type[BaseModel],
    validator: Draft202012Validator | None,
    request_id: str,
) -> tuple[BaseModel | None, str | None]:
    """Strictly validate a return model (rejecting subclass extra fields and unvalidated mutations)."""
    if not isinstance(value, expected_model):
        return None, "工具返回模型不符合声明契约。"
    try:
        # serialize_as_any exposes fields added by unregistered subclasses so extra="forbid" catches them.
        raw_payload = value.model_dump(mode="json", by_alias=True, serialize_as_any=True)
        encoded = json.dumps(raw_payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except Exception:
        return None, "工具返回模型序列化失败。"
    if validator is not None and next(validator.iter_errors(raw_payload), None) is not None:
        return None, "工具返回模型不符合输出契约定义。"
    try:
        canonical = expected_model.model_validate_json(encoded)
    except ValidationError:
        return None, "工具返回模型不符合声明契约。"
    result_meta = getattr(canonical, "result_meta", None)
    if result_meta is None or getattr(result_meta, "request_id", None) != request_id:
        return None, "工具返回结果元数据不完整或请求号不匹配。"
    return canonical, None


def _truncated_list_prefix(
    result: ListResult[Any],
    prefix_len: int,
    *,
    reason: TruncationReason = TruncationReason.SIZE_LIMIT,
) -> ListResult[Any]:
    model_cls = type(result)
    next_page = PageInfo(has_next=True, next_cursor=None) if result.page_info is not None else None
    values = {field_name: getattr(result, field_name) for field_name in model_cls.model_fields}
    values.update(
        items=list(result.items[:prefix_len]),
        count=prefix_len,
        total=result.total,
        truncated=True,
        truncation_reason=reason,
        page_info=next_page,
        result_meta=result.result_meta,
    )
    return model_cls(**values)


def build_success_result(
    raw_result: Any,
    *,
    expected_model: type[BaseModel],
    request_id: str,
    max_output_bytes: int,
    query_limits: QueryLimits | None = None,
    output_policy: OutputPolicy | None = None,
    output_context: OutputContext | None = None,
    summary_builder: Callable[[BaseModel], str] | None = None,
    output_schema: Mapping[str, Any] | None = None,
) -> CallToolResult:
    """Validate, narrow, limit, size-bound, optionally summarize, and wrap a tool's return model."""
    validator = Draft202012Validator(dict(output_schema)) if output_schema is not None else None
    canonical, validation_error = _validate_model_instance(
        raw_result,
        expected_model=expected_model,
        validator=validator,
        request_id=request_id,
    )
    if canonical is None:
        return build_error_result(
            code=PublicErrorCode.INTERNAL_ERROR,
            execution_state=UpstreamExecutionState.COMPLETED,
            request_id=request_id,
            message=validation_error,
        )

    current: BaseModel = canonical
    if output_policy is not None:
        if output_context is None:
            return build_error_result(
                code=PublicErrorCode.INTERNAL_ERROR,
                execution_state=UpstreamExecutionState.COMPLETED,
                request_id=request_id,
                message="输出策略上下文缺失。",
            )
        try:
            narrowed = output_policy.apply(copy.deepcopy(canonical), output_context)
        except Exception:
            return build_error_result(
                code=PublicErrorCode.INTERNAL_ERROR,
                execution_state=UpstreamExecutionState.COMPLETED,
                request_id=request_id,
                message="输出收窄策略执行失败。",
            )
        checked_narrowed, narrowed_error = _validate_model_instance(
            narrowed,
            expected_model=expected_model,
            validator=validator,
            request_id=request_id,
        )
        if checked_narrowed is None or not _verify_output_policy_invariants(canonical, checked_narrowed):
            return build_error_result(
                code=PublicErrorCode.INTERNAL_ERROR,
                execution_state=UpstreamExecutionState.COMPLETED,
                request_id=request_id,
                message=narrowed_error or "输出收窄策略违反结果不变量约束。",
            )
        current = checked_narrowed

    if isinstance(current, ListResult):
        if current.truncated and current.count == 0:
            return build_error_result(
                code=PublicErrorCode.INTERNAL_ERROR,
                execution_state=UpstreamExecutionState.COMPLETED,
                request_id=request_id,
                message="工具返回了空的截断列表结果。",
            )
        if query_limits is not None:
            if current.count > query_limits.max_rows:
                if query_limits.overflow_mode == "reject":
                    return build_error_result(
                        code=PublicErrorCode.LIMIT_EXCEEDED,
                        execution_state=UpstreamExecutionState.COMPLETED,
                        request_id=request_id,
                    )
                current = _truncated_list_prefix(
                    current,
                    query_limits.max_rows,
                    reason=TruncationReason.ROW_LIMIT,
                )
            if current.truncated and query_limits.overflow_mode == "reject":
                return build_error_result(
                    code=PublicErrorCode.LIMIT_EXCEEDED,
                    execution_state=UpstreamExecutionState.COMPLETED,
                    request_id=request_id,
                )

    final_model = current
    final_result = _to_structured_call_result(final_model)
    if measure_call_tool_result_bytes(final_result) > max_output_bytes:
        can_truncate = (
            isinstance(current, ListResult)
            and query_limits is not None
            and query_limits.overflow_mode == "truncate"
            and len(current.items) > 1
        )
        if not can_truncate:
            return build_error_result(
                code=PublicErrorCode.OUTPUT_TOO_LARGE,
                execution_state=UpstreamExecutionState.COMPLETED,
                request_id=request_id,
            )
        assert isinstance(current, ListResult)
        lo = 1
        hi = len(current.items) - 1
        best: tuple[BaseModel, CallToolResult] | None = None
        while lo <= hi:
            mid = (lo + hi) // 2
            candidate_model = _truncated_list_prefix(current, mid)
            candidate_result = _to_structured_call_result(candidate_model)
            if measure_call_tool_result_bytes(candidate_result) <= max_output_bytes:
                best = (candidate_model, candidate_result)
                lo = mid + 1
            else:
                hi = mid - 1
        if best is None:
            return build_error_result(
                code=PublicErrorCode.OUTPUT_TOO_LARGE,
                execution_state=UpstreamExecutionState.COMPLETED,
                request_id=request_id,
            )
        final_model, final_result = best

    if summary_builder is not None:
        try:
            summary = summary_builder(copy.deepcopy(final_model))
        except Exception:
            return build_error_result(
                code=PublicErrorCode.INTERNAL_ERROR,
                execution_state=UpstreamExecutionState.COMPLETED,
                request_id=request_id,
                message="结果摘要生成失败。",
            )
        if not valid_public_text(summary):
            return build_error_result(
                code=PublicErrorCode.INTERNAL_ERROR,
                execution_state=UpstreamExecutionState.COMPLETED,
                request_id=request_id,
                message="结果摘要格式无效。",
            )
        with_summary = CallToolResult(
            content=[TextContent(type="text", text=summary.strip())],
            structured_content=final_result.structured_content,
            is_error=False,
        )
        if measure_call_tool_result_bytes(with_summary) <= max_output_bytes:
            return with_summary

    return final_result


__all__ = [
    "DEFAULT_ERROR_MESSAGES",
    "build_error_result",
    "build_success_result",
    "measure_call_tool_result_bytes",
]
