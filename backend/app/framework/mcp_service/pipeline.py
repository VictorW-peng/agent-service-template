"""Seven-stage inbound MCP tool execution runtime."""
from __future__ import annotations

import asyncio
import contextvars
import logging
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from inspect import isawaitable
from typing import Any
from uuid import uuid4

from mcp.types import CallToolResult, Tool

from ..integrations import (
    AppResources,
    CallRunner,
    DependencyError,
    DependencyErrorCode,
    ExecutionPolicy,
    HttpClient,
    PublicErrorCode,
    UpstreamExecutionState,
    app_resources_context,
    classify_integration_error,
    integration_call_context,
)
from ..runtime.contracts import (
    AccessTarget,
    Login,
    Permit,
    Principal,
    ToolCallRef,
    classify_http_request_kind,
    current_tool_call,
    current_tool_principal,
    tool_identity,
)
from ..runtime.errors import valid_public_text
from .compiler import CompiledMCPTool
from .credentials import ConfirmationConsumer, ConfirmationError, DelegationError, arguments_digest
from .declarations import (
    MCPAccessContext,
    MCPAccessDecision,
    MCPDelegationVerifier,
    MCPPrincipal,
    OperationConflictError,
    OutputContext,
    SubjectKind,
    mcp_access_context,
)
from .results import build_error_result, build_success_result
from .store import InboundAuditRecord, MCPStore
from .validation import InputValidationError, validate_and_bind_arguments

logger = logging.getLogger(__name__)

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _sanitize_correlation_id(value: object, *, max_length: int) -> str | None:
    if type(value) is not str:
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_length or not _SAFE_ID_RE.fullmatch(cleaned):
        return None
    return cleaned


def _sanitize_operation_id(value: object) -> str | None:
    if type(value) is not str or not _SAFE_ID_RE.fullmatch(value):
        return None
    return value


@dataclass(frozen=True)
class WriteGuardOutcome:
    """Result returned by Stage 4 write-guard hook (extended in Ticket 03)."""

    operation_id: str | None = None
    error: CallToolResult | None = None
    audit_reason: str | None = None


WriteGuardHook = Callable[
    [CompiledMCPTool, MCPPrincipal, str, Mapping[str, Any], str],
    Awaitable[WriteGuardOutcome],
]


class MCPToolRuntime:
    """Deep 7-stage inbound /mcp runtime enforcing security, isolation, and audit invariants."""

    def __init__(
        self,
        *,
        tools: Sequence[CompiledMCPTool],
        delegation_verifier: MCPDelegationVerifier,
        store: MCPStore,
        app_id: str,
        app_name: str,
        app_version: str | None,
        contract_version: str | None,
        resources: AppResources,
        execution_policy: ExecutionPolicy,
        access_decide: Callable[[Login, AccessTarget], Awaitable[Permit | None]] | None = None,
        confirmation_consumer: ConfirmationConsumer | None = None,
        write_guard_hook: WriteGuardHook | None = None,
    ) -> None:
        self._ordered_tools = tuple(tools)
        self._tools = {tool.name: tool for tool in self._ordered_tools}
        self._delegation_verifier = delegation_verifier
        self._store = store
        self._app_id = app_id
        self._app_name = app_name
        self._app_version = app_version
        self._contract_version = contract_version
        self._resources = resources
        self._runner = CallRunner(execution_policy, name="mcp_inbound")
        self._access_decide = access_decide
        self._confirmation_consumer = confirmation_consumer
        self._write_guard_hook = write_guard_hook
        self._stopping = False

    def begin_shutdown(self) -> None:
        """Reject new inbound tool calls immediately while letting active calls drain."""
        self._stopping = True

    def list_tools(self) -> list[Tool]:
        return [tool.to_mcp_tool() for tool in self._ordered_tools]

    def get_tool_input_schema(self, name: str) -> Mapping[str, Any] | None:
        tool = self._tools.get(name)
        return tool.contract.input_schema if tool is not None else None

    async def _persist_audit(
        self,
        *,
        started: float,
        run_no: str,
        audit_invocation_id: str,
        related_invocation_id: str | None,
        principal: MCPPrincipal | None,
        tool: CompiledMCPTool | None,
        requested_name: str,
        operation_id: str | None,
        request_id: str,
        authorization: str,
        basis: str | None,
        dispatch: str,
        outcome: str,
        reason: str | None,
        upstream_state: str | None,
    ) -> bool:
        duration_ms = max(0, int((time.monotonic() - started) * 1000))
        safe_tool_name = (
            tool.name
            if tool is not None
            else (requested_name.strip()[:255] if valid_public_text(requested_name) else None)
        )
        record = InboundAuditRecord(
            app_name=self._app_name,
            app_version=self._app_version,
            run_no=run_no,
            invocation_id=audit_invocation_id,
            related_invocation_id=related_invocation_id,
            owner_kind=principal.subject_kind.value if principal is not None else SubjectKind.SERVICE.value,
            owner_id=principal.subject_id if principal is not None else "unauthenticated",
            service_name=principal.application_id if principal is not None else None,
            service_version=self._contract_version,
            tool_name=safe_tool_name,
            effect=tool.effect if tool is not None else None,
            confirmation_mode=tool.confirmation_mode if tool is not None else None,
            operation_id=operation_id,
            request_id=request_id,
            authorization=authorization,
            basis=basis,
            dispatch=dispatch,
            outcome=outcome,
            reason=reason,
            duration_ms=duration_ms,
            upstream_state=upstream_state,
        )
        try:
            await self._store.record_inbound_audit(record)
            return True
        except Exception:
            logger.warning(
                "stage=mcp_inbound_audit result=failed request_id=%s tool=%s",
                request_id,
                safe_tool_name or "-",
            )
            return False

    async def _verify_delegation(self, meta: Mapping[str, Any]) -> tuple[MCPPrincipal, str]:
        raw_token = meta.get("app/delegation")
        if type(raw_token) is not str or not raw_token.strip():
            raise DelegationError("missing delegation token")
        verified = self._delegation_verifier.verify(raw_token)
        if isawaitable(verified):
            verified = await verified
        if not isinstance(verified, MCPPrincipal):
            raise DelegationError("invalid principal from verifier")
        return verified, raw_token

    async def _authorize(
        self,
        *,
        tool: CompiledMCPTool,
        principal: MCPPrincipal,
        access_ctx: MCPAccessContext,
        bound_args: Mapping[str, Any],
        run_no: str,
    ) -> tuple[bool, str | None, Mapping[str, object] | None, str]:
        """Return (allowed, business_code, result_scope, basis)."""
        if principal.subject_kind is SubjectKind.SERVICE:
            if tool.effect == "write":
                return False, None, None, "service_write_forbidden"
            if tool.authorize is None:
                return False, None, None, "service_public_only_required"
            decision = tool.authorize(access_ctx)
            if isawaitable(decision):
                decision = await decision
            if not isinstance(decision, MCPAccessDecision):
                raise RuntimeError("tool.authorize returned non-MCPAccessDecision")
            if not decision.allowed:
                return False, decision.business_code, None, "mcp_authorize"
            if not (decision.result_scope is not None and decision.result_scope.get("public_only") is True):
                return False, decision.business_code, None, "service_public_only_required"
            return True, None, decision.result_scope, "mcp_authorize"

        if tool.authorize is not None:
            decision = tool.authorize(access_ctx)
            if isawaitable(decision):
                decision = await decision
            if not isinstance(decision, MCPAccessDecision):
                raise RuntimeError("tool.authorize returned non-MCPAccessDecision")
            if not decision.allowed:
                return False, decision.business_code, None, "mcp_authorize"
            return True, None, decision.result_scope, "mcp_authorize"

        if self._access_decide is None:
            raise RuntimeError("BusinessApp.access.decide is not configured")
        login = Login(principal=Principal(user_id=principal.subject_id))
        target = AccessTarget(
            app_id=self._app_id,
            kind="tool",
            source=("mcp_inbound", tool.name),
            initiator="business",
            arguments=dict(bound_args),
            run_id=run_no if run_no != "-" else None,
        )
        permit = await self._access_decide(login, target)
        if permit is None:
            return False, None, None, "access_policy"
        if not isinstance(permit, Permit):
            raise RuntimeError("access.decide returned non-Permit")
        scope: Mapping[str, object] | None = (
            {"scope_ref": permit.scope_ref} if permit.scope_ref is not None else None
        )
        return True, None, scope, "access_policy"

    async def _default_write_guard(
        self,
        tool: CompiledMCPTool,
        principal: MCPPrincipal,
        digest: str,
        meta: Mapping[str, Any],
        request_id: str,
    ) -> WriteGuardOutcome:
        operation_id = _sanitize_operation_id(meta.get("app/operation_id"))
        if operation_id is None:
            return WriteGuardOutcome(
                error=build_error_result(
                    code=PublicErrorCode.INVALID_ARGUMENT,
                    execution_state=UpstreamExecutionState.NOT_SENT,
                    request_id=request_id,
                    message="写入工具必须提供合法的 app/operation_id。",
                ),
                audit_reason="mcp_invalid_argument",
            )
        if tool.confirmation_mode == "direct":
            if not tool.low_risk:
                return WriteGuardOutcome(
                    operation_id=operation_id,
                    error=build_error_result(
                        code=PublicErrorCode.CONFIRMATION_REQUIRED,
                        execution_state=UpstreamExecutionState.NOT_SENT,
                        request_id=request_id,
                    ),
                    audit_reason="mcp_confirmation_required",
                )
            return WriteGuardOutcome(operation_id=operation_id)

        raw_conf = meta.get("app/confirmation")
        if raw_conf is None or (type(raw_conf) is str and not raw_conf.strip()):
            return WriteGuardOutcome(
                operation_id=operation_id,
                error=build_error_result(
                    code=PublicErrorCode.CONFIRMATION_REQUIRED,
                    execution_state=UpstreamExecutionState.NOT_SENT,
                    request_id=request_id,
                ),
                audit_reason="mcp_confirmation_required",
            )
        if type(raw_conf) is not str or self._confirmation_consumer is None:
            return WriteGuardOutcome(
                operation_id=operation_id,
                error=build_error_result(
                    code=PublicErrorCode.CONFIRMATION_INVALID,
                    execution_state=UpstreamExecutionState.NOT_SENT,
                    request_id=request_id,
                ),
                audit_reason="mcp_confirmation_invalid",
            )
        try:
            await self._confirmation_consumer.consume(
                raw_conf,
                principal=principal,
                tool_name=tool.name,
                operation_id=operation_id,
                args_digest=digest,
            )
        except ConfirmationError:
            return WriteGuardOutcome(
                operation_id=operation_id,
                error=build_error_result(
                    code=PublicErrorCode.CONFIRMATION_INVALID,
                    execution_state=UpstreamExecutionState.NOT_SENT,
                    request_id=request_id,
                ),
                audit_reason="mcp_confirmation_invalid",
            )
        except Exception:
            logger.warning(
                "stage=mcp_confirmation_consume result=storage_error request_id=%s tool=%s",
                request_id,
                tool.name,
            )
            return WriteGuardOutcome(
                operation_id=operation_id,
                error=build_error_result(
                    code=PublicErrorCode.DEPENDENCY_UNAVAILABLE,
                    execution_state=UpstreamExecutionState.NOT_SENT,
                    request_id=request_id,
                    message="确认防重放存储暂不可用，请求未发出。",
                ),
                audit_reason="mcp_dependency_unavailable",
            )
        return WriteGuardOutcome(operation_id=operation_id)

    async def call_tool(
        self,
        name: str,
        raw_arguments: Any,
        meta: Mapping[str, Any] | None = None,
    ) -> CallToolResult:
        started = time.monotonic()
        meta_map: Mapping[str, Any] = meta if isinstance(meta, Mapping) else {}
        request_id = uuid4().hex
        audit_invocation_id = f"mcp:{uuid4().hex}"
        run_no = _sanitize_correlation_id(meta_map.get("app/run_id"), max_length=64) or "-"
        related_invocation_id = _sanitize_correlation_id(meta_map.get("app/invocation_id"), max_length=128)
        tool = self._tools.get(name) if isinstance(name, str) else None
        principal: MCPPrincipal | None = None
        operation_id: str | None = (
            None
            if (tool is not None and tool.is_internal_receipt_tool)
            else _sanitize_operation_id(meta_map.get("app/operation_id"))
        )

        if self._stopping:
            res = build_error_result(
                code=PublicErrorCode.DEPENDENCY_UNAVAILABLE,
                execution_state=UpstreamExecutionState.NOT_SENT,
                request_id=request_id,
                message="服务正在停机，已停止接收新的工具调用。",
            )
            await self._persist_audit(
                started=started,
                run_no=run_no,
                audit_invocation_id=audit_invocation_id,
                related_invocation_id=related_invocation_id,
                principal=None,
                tool=tool,
                requested_name=name if isinstance(name, str) else "",
                operation_id=operation_id,
                request_id=request_id,
                authorization="not_checked",
                basis="shutdown",
                dispatch="not_sent",
                outcome="not_executed",
                reason="mcp_dependency_unavailable",
                upstream_state=UpstreamExecutionState.NOT_SENT.value,
            )
            return res

        # Stage 1: Mandatory delegation verification in all environments.
        try:
            principal, raw_delegation = await self._verify_delegation(meta_map)
        except Exception:
            res = build_error_result(
                code=PublicErrorCode.UNAUTHENTICATED,
                execution_state=UpstreamExecutionState.NOT_SENT,
                request_id=request_id,
            )
            await self._persist_audit(
                started=started,
                run_no=run_no,
                audit_invocation_id=audit_invocation_id,
                related_invocation_id=related_invocation_id,
                principal=None,
                tool=tool,
                requested_name=name if isinstance(name, str) else "",
                operation_id=operation_id,
                request_id=request_id,
                authorization="denied",
                basis="delegation",
                dispatch="not_sent",
                outcome="not_executed",
                reason="mcp_unauthenticated",
                upstream_state=UpstreamExecutionState.NOT_SENT.value,
            )
            return res

        # Stage 2: Tool lookup, canonical raw args_digest, and strict argument validation.
        if tool is None:
            res = build_error_result(
                code=PublicErrorCode.INVALID_ARGUMENT,
                execution_state=UpstreamExecutionState.NOT_SENT,
                request_id=request_id,
                message="目标工具不存在。",
            )
            await self._persist_audit(
                started=started,
                run_no=run_no,
                audit_invocation_id=audit_invocation_id,
                related_invocation_id=related_invocation_id,
                principal=principal,
                tool=None,
                requested_name=name if isinstance(name, str) else "",
                operation_id=operation_id,
                request_id=request_id,
                authorization="not_checked",
                basis=None,
                dispatch="not_sent",
                outcome="not_executed",
                reason="mcp_invalid_argument",
                upstream_state=UpstreamExecutionState.NOT_SENT.value,
            )
            return res

        try:
            digest_source = {} if raw_arguments is None else raw_arguments
            digest = arguments_digest(digest_source)
            bound_args = validate_and_bind_arguments(raw_arguments, tool.contract)
        except (InputValidationError, ValueError) as exc:
            message = exc.public_message if isinstance(exc, InputValidationError) else "参数必须为合法的 JSON 对象。"
            res = build_error_result(
                code=PublicErrorCode.INVALID_ARGUMENT,
                execution_state=UpstreamExecutionState.NOT_SENT,
                request_id=request_id,
                message=message,
            )
            await self._persist_audit(
                started=started,
                run_no=run_no,
                audit_invocation_id=audit_invocation_id,
                related_invocation_id=related_invocation_id,
                principal=principal,
                tool=tool,
                requested_name=tool.name,
                operation_id=operation_id,
                request_id=request_id,
                authorization="not_checked",
                basis=None,
                dispatch="not_sent",
                outcome="not_executed",
                reason="mcp_invalid_argument",
                upstream_state=UpstreamExecutionState.NOT_SENT.value,
            )
            return res

        if tool.is_internal_receipt_tool and isinstance(bound_args.get("operation_id"), str):
            operation_id = _sanitize_operation_id(bound_args["operation_id"]) or operation_id

        # Stage 3: Scopes, service account redline, and authorization bridge.
        if not set(tool.required_scopes).issubset(principal.scopes):
            res = build_error_result(
                code=PublicErrorCode.ACCESS_DENIED,
                execution_state=UpstreamExecutionState.NOT_SENT,
                request_id=request_id,
            )
            await self._persist_audit(
                started=started,
                run_no=run_no,
                audit_invocation_id=audit_invocation_id,
                related_invocation_id=related_invocation_id,
                principal=principal,
                tool=tool,
                requested_name=tool.name,
                operation_id=operation_id,
                request_id=request_id,
                authorization="denied",
                basis="required_scopes",
                dispatch="not_sent",
                outcome="not_executed",
                reason="mcp_access_denied",
                upstream_state=UpstreamExecutionState.NOT_SENT.value,
            )
            return res

        pending_ctx = MCPAccessContext(
            principal=principal,
            tool_name=tool.name,
            arguments=bound_args,
            request_id=request_id,
            operation_id=operation_id,
            args_digest=digest,
        )
        try:
            allowed, auth_biz_code, result_scope, auth_basis = await self._authorize(
                tool=tool,
                principal=principal,
                access_ctx=pending_ctx,
                bound_args=bound_args,
                run_no=run_no,
            )
        except Exception:
            res = build_error_result(
                code=PublicErrorCode.INTERNAL_ERROR,
                execution_state=UpstreamExecutionState.NOT_SENT,
                request_id=request_id,
                message="授权策略执行异常。",
            )
            await self._persist_audit(
                started=started,
                run_no=run_no,
                audit_invocation_id=audit_invocation_id,
                related_invocation_id=related_invocation_id,
                principal=principal,
                tool=tool,
                requested_name=tool.name,
                operation_id=operation_id,
                request_id=request_id,
                authorization="unavailable",
                basis="authorize_error",
                dispatch="not_sent",
                outcome="not_executed",
                reason="mcp_internal_error",
                upstream_state=UpstreamExecutionState.NOT_SENT.value,
            )
            return res

        if not allowed:
            res = build_error_result(
                code=PublicErrorCode.ACCESS_DENIED,
                execution_state=UpstreamExecutionState.NOT_SENT,
                request_id=request_id,
                business_code=auth_biz_code,
            )
            await self._persist_audit(
                started=started,
                run_no=run_no,
                audit_invocation_id=audit_invocation_id,
                related_invocation_id=related_invocation_id,
                principal=principal,
                tool=tool,
                requested_name=tool.name,
                operation_id=operation_id,
                request_id=request_id,
                authorization="denied",
                basis=auth_basis,
                dispatch="not_sent",
                outcome="not_executed",
                reason="mcp_access_denied",
                upstream_state=UpstreamExecutionState.NOT_SENT.value,
            )
            return res

        # Stage 4: Write operation guard (operation_id + ConfirmationConsumer single-use JTI).
        if tool.effect == "write":
            if self._write_guard_hook is not None:
                guard_outcome = await self._write_guard_hook(tool, principal, digest, meta_map, request_id)
            else:
                guard_outcome = await self._default_write_guard(tool, principal, digest, meta_map, request_id)
            if guard_outcome.operation_id is not None:
                operation_id = guard_outcome.operation_id
            if guard_outcome.error is not None:
                await self._persist_audit(
                    started=started,
                    run_no=run_no,
                    audit_invocation_id=audit_invocation_id,
                    related_invocation_id=related_invocation_id,
                    principal=principal,
                    tool=tool,
                    requested_name=tool.name,
                    operation_id=operation_id,
                    request_id=request_id,
                    authorization="allowed",
                    basis=auth_basis,
                    dispatch="not_sent",
                    outcome="not_executed",
                    reason=guard_outcome.audit_reason or "mcp_confirmation_invalid",
                    upstream_state=UpstreamExecutionState.NOT_SENT.value,
                )
                return guard_outcome.error

        # Stage 5: Context binding, managed HttpClient injection, and supervised execution.
        active_ctx = MCPAccessContext(
            principal=principal,
            tool_name=tool.name,
            arguments=bound_args,
            request_id=request_id,
            operation_id=operation_id,
            args_digest=digest,
            result_scope=result_scope,
        )
        dispatched = False
        write_dispatched = False
        write_lock = asyncio.Lock()

        async def before_http(sender: Any, request: Any) -> None:
            nonlocal dispatched, write_dispatched
            if (
                current_tool_principal().user_id != principal.subject_id
                or current_tool_call().invocation_id != audit_invocation_id
            ):
                raise DependencyError(
                    DependencyErrorCode.QUERY_SCOPE_DENIED,
                    UpstreamExecutionState.NOT_SENT,
                    "请求上下文身份不一致，请求未发出。",
                )
            kind = classify_http_request_kind(request.extensions)
            if kind == "invalid":
                raise DependencyError(
                    DependencyErrorCode.QUERY_SCOPE_DENIED,
                    UpstreamExecutionState.NOT_SENT,
                    "非法的 HTTP 操作标记，请求未发出。",
                )
            if tool.effect == "read":
                if kind == "write":
                    raise DependencyError(
                        DependencyErrorCode.QUERY_SCOPE_DENIED,
                        UpstreamExecutionState.NOT_SENT,
                        "只读工具禁止发起写入标记的 HTTP 请求。",
                    )
                dispatched = True
                return
            if kind is None:
                raise DependencyError(
                    DependencyErrorCode.QUERY_SCOPE_DENIED,
                    UpstreamExecutionState.NOT_SENT,
                    "写入工具的 HTTP 请求必须显式标记读写类型。",
                )
            async with write_lock:
                if kind == "write":
                    if write_dispatched:
                        raise DependencyError(
                            DependencyErrorCode.QUERY_SCOPE_DENIED,
                            UpstreamExecutionState.UNKNOWN,
                            "写入工具仅允许单次写派发。",
                        )
                    write_dispatched = True
                dispatched = True

        def on_write_dispatch() -> None:
            nonlocal dispatched, write_dispatched
            if tool.effect == "read":
                raise DependencyError(
                    DependencyErrorCode.QUERY_SCOPE_DENIED,
                    UpstreamExecutionState.NOT_SENT,
                    "只读工具禁止派发写入操作。",
                )
            if write_dispatched:
                raise DependencyError(
                    DependencyErrorCode.QUERY_SCOPE_DENIED,
                    UpstreamExecutionState.UNKNOWN,
                    "写入工具仅允许单次写派发。",
                )
            write_dispatched = True
            dispatched = True

        def check_active() -> None:
            return None

        injected_client: HttpClient | None = None
        if tool.contract.injected_resource is not None:
            try:
                resource = self._resources.get(tool.contract.injected_resource)
            except Exception as exc:
                failure = classify_integration_error(exc)
                code = failure.public_code if failure else PublicErrorCode.DEPENDENCY_UNAVAILABLE
                state = failure.upstream_state if failure else UpstreamExecutionState.NOT_SENT
                msg = failure.public_message if failure else None
                res = build_error_result(code=code, execution_state=state, request_id=request_id, message=msg)
                await self._persist_audit(
                    started=started,
                    run_no=run_no,
                    audit_invocation_id=audit_invocation_id,
                    related_invocation_id=related_invocation_id,
                    principal=principal,
                    tool=tool,
                    requested_name=tool.name,
                    operation_id=operation_id,
                    request_id=request_id,
                    authorization="allowed",
                    basis=auth_basis,
                    dispatch="not_sent",
                    outcome="not_executed",
                    reason=f"mcp_{code.value.lower()}",
                    upstream_state=state.value,
                )
                return res
            if not isinstance(resource, HttpClient):
                res = build_error_result(
                    code=PublicErrorCode.INTERNAL_ERROR,
                    execution_state=UpstreamExecutionState.NOT_SENT,
                    request_id=request_id,
                    message="托管资源类型不是 HttpClient。",
                )
                await self._persist_audit(
                    started=started,
                    run_no=run_no,
                    audit_invocation_id=audit_invocation_id,
                    related_invocation_id=related_invocation_id,
                    principal=principal,
                    tool=tool,
                    requested_name=tool.name,
                    operation_id=operation_id,
                    request_id=request_id,
                    authorization="allowed",
                    basis=auth_basis,
                    dispatch="not_sent",
                    outcome="not_executed",
                    reason="mcp_internal_error",
                    upstream_state=UpstreamExecutionState.NOT_SENT.value,
                )
                return res
            injected_client = resource

        call_ref = ToolCallRef(run_id=run_no, invocation_id=audit_invocation_id, operation_id=operation_id)
        tool_principal = Principal(user_id=principal.subject_id)

        async def _invoke_tool() -> Any:
            nonlocal dispatched
            with (
                app_resources_context(self._resources),
                integration_call_context(
                    run_id=run_no if run_no != "-" else None,
                    invocation_id=audit_invocation_id,
                    request_id=request_id,
                    operation_id=operation_id,
                    before_http=before_http,
                    on_write_dispatch=on_write_dispatch,
                ),
                tool_identity(tool_principal, raw_delegation, check_active, call_ref),
                mcp_access_context(active_ctx),
            ):
                if tool.contract.is_async:
                    if injected_client is not None:
                        return await tool.function(injected_client, **bound_args)
                    dispatched = True
                    return await tool.function(**bound_args)
                dispatched = True
                copied = contextvars.copy_context()
                return await self._runner.run_blocking(lambda: copied.run(tool.function, **bound_args))

        try:
            if tool.contract.is_async:
                raw_result = await self._runner.run_async(_invoke_tool)
            else:
                raw_result = await _invoke_tool()
        except asyncio.CancelledError:
            effective_sent = (
                write_dispatched
                if (tool.effect == "write" and tool.contract.injected_resource is not None)
                else (dispatched or write_dispatched)
            )
            await self._persist_audit(
                started=started,
                run_no=run_no,
                audit_invocation_id=audit_invocation_id,
                related_invocation_id=related_invocation_id,
                principal=principal,
                tool=tool,
                requested_name=tool.name,
                operation_id=operation_id,
                request_id=request_id,
                authorization="allowed",
                basis=auth_basis,
                dispatch="uncertain" if effective_sent else "not_sent",
                outcome="unknown" if effective_sent else "not_executed",
                reason="mcp_cancelled",
                upstream_state=(
                    UpstreamExecutionState.UNKNOWN.value
                    if effective_sent
                    else UpstreamExecutionState.NOT_SENT.value
                ),
            )
            raise
        except Exception as exc:
            error_code, exec_state, err_msg, biz_code = self._classify_execution_error(
                exc,
                tool=tool,
                dispatched=dispatched,
                write_dispatched=write_dispatched,
            )
            res = build_error_result(
                code=error_code,
                execution_state=exec_state,
                request_id=request_id,
                message=err_msg,
                business_code=biz_code,
            )
            effective_sent = (
                write_dispatched
                if (tool.effect == "write" and tool.contract.injected_resource is not None)
                else (dispatched or write_dispatched)
            )
            audit_dispatch, audit_outcome = _audit_state_for_error(exec_state, dispatched=effective_sent)
            await self._persist_audit(
                started=started,
                run_no=run_no,
                audit_invocation_id=audit_invocation_id,
                related_invocation_id=related_invocation_id,
                principal=principal,
                tool=tool,
                requested_name=tool.name,
                operation_id=operation_id,
                request_id=request_id,
                authorization="allowed",
                basis=auth_basis,
                dispatch=audit_dispatch,
                outcome=audit_outcome,
                reason=f"mcp_{error_code.value.lower()}",
                upstream_state=exec_state.value,
            )
            return res

        if tool.effect == "write" and tool.contract.injected_resource is not None and not write_dispatched:
            res = build_error_result(
                code=PublicErrorCode.INTERNAL_ERROR,
                execution_state=UpstreamExecutionState.NOT_SENT,
                request_id=request_id,
                message="写入工具未发出任何写入请求。",
            )
            await self._persist_audit(
                started=started,
                run_no=run_no,
                audit_invocation_id=audit_invocation_id,
                related_invocation_id=related_invocation_id,
                principal=principal,
                tool=tool,
                requested_name=tool.name,
                operation_id=operation_id,
                request_id=request_id,
                authorization="allowed",
                basis=auth_basis,
                dispatch="not_sent",
                outcome="not_executed",
                reason="mcp_internal_error",
                upstream_state=UpstreamExecutionState.NOT_SENT.value,
            )
            return res

        # Stage 6: OutputPolicy verification, byte bounding / binary-search truncation, optional summary.
        call_result = build_success_result(
            raw_result,
            expected_model=tool.contract.return_model,
            request_id=request_id,
            max_output_bytes=tool.max_output_bytes,
            query_limits=tool.query_limits,
            output_policy=tool.output_policy,
            output_context=OutputContext(tool_name=tool.name, request_id=request_id, scope=result_scope),
            summary_builder=tool.summary_builder,
        )

        # Stage 7: Persist audit record.
        if call_result.is_error:
            err_meta = (call_result.meta or {}).get("app/tool_error", {})
            err_code_str = str(err_meta.get("code", PublicErrorCode.INTERNAL_ERROR.value)).lower()
            err_state_str = str(err_meta.get("execution_state", UpstreamExecutionState.COMPLETED.value))
            await self._persist_audit(
                started=started,
                run_no=run_no,
                audit_invocation_id=audit_invocation_id,
                related_invocation_id=related_invocation_id,
                principal=principal,
                tool=tool,
                requested_name=tool.name,
                operation_id=operation_id,
                request_id=request_id,
                authorization="allowed",
                basis=auth_basis,
                dispatch="dispatched",
                outcome="failed",
                reason=f"mcp_{err_code_str}",
                upstream_state=err_state_str,
            )
        else:
            await self._persist_audit(
                started=started,
                run_no=run_no,
                audit_invocation_id=audit_invocation_id,
                related_invocation_id=related_invocation_id,
                principal=principal,
                tool=tool,
                requested_name=tool.name,
                operation_id=operation_id,
                request_id=request_id,
                authorization="allowed",
                basis=auth_basis,
                dispatch="dispatched",
                outcome="success",
                reason=None,
                upstream_state=UpstreamExecutionState.COMPLETED.value,
            )
        return call_result

    def _classify_execution_error(
        self,
        exc: Exception,
        *,
        tool: CompiledMCPTool,
        dispatched: bool,
        write_dispatched: bool,
    ) -> tuple[PublicErrorCode, UpstreamExecutionState, str | None, str | None]:
        if isinstance(exc, OperationConflictError):
            return PublicErrorCode.OPERATION_CONFLICT, UpstreamExecutionState.NOT_SENT, None, exc.business_code
        failure = classify_integration_error(exc)
        if failure is not None:
            state = failure.upstream_state
            if tool.effect == "write" and not write_dispatched and state is UpstreamExecutionState.COMPLETED:
                state = UpstreamExecutionState.NOT_SENT
            elif tool.effect == "write" and write_dispatched and state is UpstreamExecutionState.NOT_SENT:
                state = UpstreamExecutionState.UNKNOWN
            return failure.public_code, state, failure.public_message, failure.business_code
        if tool.effect == "write" and tool.contract.injected_resource is not None:
            state = UpstreamExecutionState.UNKNOWN if write_dispatched else UpstreamExecutionState.NOT_SENT
        else:
            state = UpstreamExecutionState.UNKNOWN if (dispatched or write_dispatched) else UpstreamExecutionState.NOT_SENT
        return PublicErrorCode.INTERNAL_ERROR, state, None, None


def _audit_state_for_error(
    state: UpstreamExecutionState,
    *,
    dispatched: bool,
) -> tuple[str, str]:
    if state is UpstreamExecutionState.NOT_SENT:
        return "not_sent", "not_executed"
    if state is UpstreamExecutionState.UNKNOWN:
        return ("dispatched" if dispatched else "uncertain"), "unknown"
    return "dispatched", "failed"


__all__ = [
    "MCPToolRuntime",
    "WriteGuardHook",
    "WriteGuardOutcome",
]
