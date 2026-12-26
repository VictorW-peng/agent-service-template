"""Stateless managed HTTP client with fixed Origin, safe streaming, and integration hooks."""
from __future__ import annotations

import math
import re
import urllib.parse
import zlib
from collections.abc import Mapping
from contextvars import ContextVar
from typing import Any

import httpx

from .context import current_integration_context
from .errors import (
    CapabilityNotReadyError,
    DependencyError,
    DependencyErrorCode,
    UpstreamExecutionState,
)
from .policy import ExecutionPolicy, MAX_HTTP_RESPONSE_BYTES
from .runner import CallRunner

CORRELATION_RUN_ID_HEADER = "X-Agent-Run-ID"
CORRELATION_INVOCATION_ID_HEADER = "X-Agent-Invocation-ID"

_RESERVED_CORRELATION_HEADERS = frozenset({
    CORRELATION_RUN_ID_HEADER.lower(),
    CORRELATION_INVOCATION_ID_HEADER.lower(),
})

_FORBIDDEN_STATIC_HEADERS = _RESERVED_CORRELATION_HEADERS | frozenset({
    "cookie",
    "host",
    "content-length",
    "transfer-encoding",
    "connection",
    "keep-alive",
    "proxy-connection",
    "te",
    "trailer",
    "upgrade",
})

ALLOWED_CALL_HEADERS = frozenset({
    "accept",
    "accept-language",
    "content-type",
    "idempotency-key",
    "if-match",
    "if-none-match",
    "if-modified-since",
    "if-unmodified-since",
    "x-request-id",
    "x-correlation-id",
    "x-idempotency-key",
    "traceparent",
    "tracestate",
})

_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_HTTP_METHOD_RE = re.compile(r"^[A-Z]+$")
_current_wire_flag: ContextVar[list[bool] | None] = ContextVar("integration_http_wire_flag", default=None)


class _NoopCookies(httpx.Cookies):
    """Cookie jar replacement that never stores or sends cookies across calls."""

    def extract_cookies(self, response: httpx.Response) -> None:
        return None

    def set_cookie_header(self, request: httpx.Request) -> None:
        return None

    def set(self, name: str, value: str, domain: str = "", path: str = "/") -> None:
        return None

    def update(self, cookies: Any = None) -> None:
        return None


def _origin(url: httpx.URL) -> tuple[str, str, int]:
    scheme = url.scheme.lower()
    host = (url.host or "").lower()
    if url.port is not None:
        port = url.port
    elif scheme == "https":
        port = 443
    elif scheme == "http":
        port = 80
    else:
        port = -1
    return (scheme, host, port)


def _has_control_chars(value: str, *, forbid_space: bool = False) -> bool:
    for ch in value:
        code = ord(ch)
        if forbid_space:
            if code <= 0x20 or code == 0x7F:
                return True
        elif code < 0x20 or code == 0x7F:
            return True
    return False


def _validate_base_url(raw: str) -> tuple[httpx.URL, tuple[str, str, int], str]:
    if type(raw) is not str or not raw or _has_control_chars(raw, forbid_space=True) or "\\" in raw:
        raise ValueError("base_url must be a valid absolute http/https URL without whitespace or backslashes")
    try:
        url = httpx.URL(raw)
    except Exception as exc:
        raise ValueError("base_url is not a valid URL") from exc
    if url.scheme.lower() not in {"http", "https"}:
        raise ValueError("base_url scheme must be http or https")
    if not url.host:
        raise ValueError("base_url must include a host")
    if url.userinfo:
        raise ValueError("base_url must not contain embedded credentials")
    if url.query or url.fragment:
        raise ValueError("base_url must not contain query parameters or fragments")
    decoded_path = urllib.parse.unquote(url.path)
    if "\\" in decoded_path or _has_control_chars(decoded_path):
        raise ValueError("base_url path contains forbidden characters")
    if any(segment in {".", ".."} for segment in decoded_path.split("/")):
        raise ValueError("base_url path must not contain dot segments")
    base_path = url.path.rstrip("/")
    return url, _origin(url), base_path


def _validate_header_entry(name: object, value: object) -> tuple[str, str]:
    if type(name) is not str or not name or not _HEADER_NAME_RE.fullmatch(name):
        raise ValueError("Invalid HTTP header name")
    if type(value) is not str or "\r" in value or "\n" in value or "\x00" in value:
        raise ValueError(f"Invalid HTTP header value for {name}")
    return name, value


def _validate_static_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    if headers is None:
        return {}
    if not isinstance(headers, Mapping):
        raise ValueError("headers must be a mapping")
    cleaned: dict[str, str] = {}
    for raw_name, raw_value in headers.items():
        name, value = _validate_header_entry(raw_name, raw_value)
        lowered = name.lower()
        if lowered in _FORBIDDEN_STATIC_HEADERS:
            raise ValueError(f"Forbidden default HTTP header: {name}")
        cleaned[name] = value
    return cleaned


def _validate_call_headers(headers: Mapping[str, str] | None) -> dict[str, str]:
    if headers is None:
        return {}
    if not isinstance(headers, Mapping):
        raise ValueError("headers must be a mapping")
    cleaned: dict[str, str] = {}
    for raw_name, raw_value in headers.items():
        name, value = _validate_header_entry(raw_name, raw_value)
        lowered = name.lower()
        if lowered not in ALLOWED_CALL_HEADERS:
            raise ValueError(f"Call-level HTTP header is not in allowlist: {name}")
        cleaned[name] = value
    return cleaned


def _validate_params(params: Mapping[str, Any] | None) -> dict[str, str] | None:
    if params is None:
        return None
    if not isinstance(params, Mapping):
        raise ValueError("params must be a mapping")
    cleaned: dict[str, str] = {}
    for key, value in params.items():
        if type(key) is not str or not key or "\r" in key or "\n" in key or "\x00" in key:
            raise ValueError("Query parameter name must be a non-empty valid string")
        if type(value) is bool:
            cleaned[key] = "true" if value else "false"
        elif type(value) is int:
            cleaned[key] = str(value)
        elif type(value) is float:
            if not math.isfinite(value):
                raise ValueError(f"Query parameter {key} must be finite")
            cleaned[key] = str(value)
        elif type(value) is str:
            if "\r" in value or "\n" in value or "\x00" in value:
                raise ValueError(f"Query parameter {key} contains forbidden control characters")
            cleaned[key] = value
        else:
            raise ValueError(f"Query parameter {key} must be a scalar (str, int, float, or bool)")
    return cleaned


def _validate_method(method: str) -> str:
    if type(method) is not str or not method:
        raise ValueError("HTTP method must be a non-empty string")
    normalized = method.upper()
    if not _HTTP_METHOD_RE.fullmatch(normalized):
        raise ValueError(f"Invalid HTTP method: {method}")
    return normalized


def _parse_content_encodings(headers: httpx.Headers) -> list[str]:
    codings: list[str] = []
    for raw in headers.get_list("content-encoding"):
        for token in raw.split(","):
            item = token.strip().lower()
            if item and item != "identity":
                codings.append(item)
    return codings


def _parse_declared_content_length(headers: httpx.Headers) -> int | None:
    values = headers.get_list("content-length")
    if not values:
        return None
    parsed: int | None = None
    for raw in values:
        stripped = raw.strip()
        if not stripped.isascii() or not stripped.isdigit():
            return None
        current = int(stripped)
        if parsed is None:
            parsed = current
        elif parsed != current:
            return max(parsed, current)
    return parsed


class _IncrementalDecompressor:
    """Streaming decompressor enforcing a strict upper bound on decompressed output."""

    def __init__(self, coding: str) -> None:
        self._coding = coding
        self._is_gzip = coding in {"gzip", "x-gzip"}
        if self._is_gzip:
            self._decompressor = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
            self._allow_raw_fallback = False
        elif coding == "deflate":
            self._decompressor = zlib.decompressobj(wbits=zlib.MAX_WBITS)
            self._allow_raw_fallback = True
        else:
            raise ValueError(f"Unsupported coding: {coding}")

    def decompress(self, chunk: bytes, max_length: int) -> tuple[bytes, bool]:
        """Decompress chunk with output capped at max_length. Returns (data, exceeded)."""
        if not chunk:
            return b"", False
        out_parts: list[bytes] = []
        produced = 0
        pending = chunk
        while pending:
            if self._decompressor.eof:
                if self._is_gzip:
                    self._decompressor = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
                else:
                    raise zlib.error("Unexpected trailing data after deflate stream")
            remaining = max_length - produced
            if remaining <= 0:
                return b"".join(out_parts), True
            try:
                piece = self._decompressor.decompress(pending, remaining)
                self._allow_raw_fallback = False
            except zlib.error:
                if not self._allow_raw_fallback:
                    raise
                self._allow_raw_fallback = False
                self._decompressor = zlib.decompressobj(wbits=-zlib.MAX_WBITS)
                piece = self._decompressor.decompress(pending, remaining)
            if piece:
                out_parts.append(piece)
                produced += len(piece)
            if self._decompressor.unconsumed_tail:
                return b"".join(out_parts), True
            if self._decompressor.eof:
                unused = self._decompressor.unused_data
                if unused:
                    if self._is_gzip:
                        self._decompressor = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
                        pending = unused
                        continue
                    raise zlib.error("Unexpected trailing data after deflate stream")
            pending = b""
        return b"".join(out_parts), False

    @property
    def eof(self) -> bool:
        return self._decompressor.eof

    def flush(self) -> bytes:
        return self._decompressor.flush()


class HttpClient:
    """Stateless managed HTTP client enforcing fixed Origin, safe limits, and integration hooks."""

    ALLOWED_CALL_HEADERS = ALLOWED_CALL_HEADERS

    def __init__(
        self,
        base_url: str,
        *,
        policy: ExecutionPolicy,
        headers: Mapping[str, str] | None = None,
        auth: httpx.Auth | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        name: str = "http",
        propagate_correlation: bool = False,
        max_response_bytes: int | None = None,
    ) -> None:
        if not isinstance(policy, ExecutionPolicy):
            raise TypeError("policy must be an ExecutionPolicy")
        if type(name) is not str or not name.strip():
            raise ValueError("name must be a non-empty string")
        if type(propagate_correlation) is not bool:
            raise ValueError("propagate_correlation must be a bool")

        resolved_max_bytes = policy.http_max_response_bytes if max_response_bytes is None else max_response_bytes
        if type(resolved_max_bytes) is not int or not 1 <= resolved_max_bytes <= policy.http_max_response_bytes:
            raise ValueError(
                f"max_response_bytes must be an integer between 1 and {policy.http_max_response_bytes}"
            )

        parsed_url, fixed_origin, base_path = _validate_base_url(base_url)
        static_headers = _validate_static_headers(headers)
        if not any(key.lower() == "accept-encoding" for key in static_headers):
            static_headers["Accept-Encoding"] = "gzip, deflate"

        self._base_url = parsed_url
        self._origin = fixed_origin
        self._base_path = base_path
        self._policy = policy
        self._name = name.strip()
        self._static_headers = static_headers
        self._auth = auth
        self._transport = transport
        self._propagate_correlation = propagate_correlation
        self._max_response_bytes = resolved_max_bytes
        self._runner = CallRunner(
            policy,
            name=self._name,
            max_concurrency=policy.http_max_concurrency,
        )
        self._client: httpx.AsyncClient | None = None
        self._closed = False

    @property
    def base_url(self) -> str:
        return str(self._base_url)

    @property
    def name(self) -> str:
        return self._name

    @property
    def policy(self) -> ExecutionPolicy:
        return self._policy

    @property
    def max_response_bytes(self) -> int:
        return self._max_response_bytes

    @property
    def propagate_correlation(self) -> bool:
        return self._propagate_correlation

    def _resolve_url(self, path: str) -> httpx.URL:
        if type(path) is not str or not path:
            raise ValueError("path must be a non-empty relative path starting with '/'")
        if not path.startswith("/") or path.startswith("//"):
            raise ValueError("path must start with a single '/'")
        if "\\" in path or "?" in path or "#" in path or _has_control_chars(path, forbid_space=True):
            raise ValueError("path contains forbidden characters")
        decoded = urllib.parse.unquote(path)
        if "\\" in decoded or "?" in decoded or "#" in decoded or _has_control_chars(decoded, forbid_space=True):
            raise ValueError("decoded path contains forbidden characters")
        if any(segment in {".", ".."} for segment in decoded.split("/")):
            raise ValueError("path must not contain dot segments")
        full_path = f"{self._base_path}{path}"
        target = self._base_url.copy_with(path=full_path)
        if _origin(target) != self._origin:
            raise ValueError("Resolved URL escaped fixed Origin")
        return target

    async def _before_send_hook(self, request: httpx.Request) -> None:
        # 1. Always enforce fixed Origin AFTER any httpx.Auth mutation.
        if _origin(request.url) != self._origin:
            raise ValueError("HTTP request URL escaped fixed Origin")

        # 2. Enforce active IntegrationCallContext right before wire send.
        ctx = current_integration_context()
        if ctx is not None and not ctx.active:
            raise RuntimeError("Integration call context is no longer active")

        # 3. Strip any existing/spoofed correlation headers; attach only if explicitly allowed & safe.
        request.headers.pop(CORRELATION_RUN_ID_HEADER, None)
        request.headers.pop(CORRELATION_INVOCATION_ID_HEADER, None)
        if (
            self._propagate_correlation
            and _origin(request.url) == self._origin
            and ctx is not None
            and ctx.active
        ):
            if isinstance(ctx.run_id, str) and ctx.run_id.strip():
                request.headers[CORRELATION_RUN_ID_HEADER] = ctx.run_id.strip()
            if isinstance(ctx.invocation_id, str) and ctx.invocation_id.strip():
                request.headers[CORRELATION_INVOCATION_ID_HEADER] = ctx.invocation_id.strip()

        # 4. Mark wire transmission as started right before httpx invokes the transport.
        wire_flag = _current_wire_flag.get()
        if wire_flag is not None:
            wire_flag[0] = True

    async def start(self) -> None:
        if self._closed:
            raise RuntimeError("HttpClient has been closed")
        if self._client is not None:
            return
        timeout = httpx.Timeout(
            connect=self._policy.http_connect_timeout_seconds,
            read=self._policy.http_read_timeout_seconds,
            write=self._policy.http_read_timeout_seconds,
            pool=self._policy.http_connect_timeout_seconds,
        )
        limits = httpx.Limits(
            max_connections=self._policy.http_max_concurrency,
            max_keepalive_connections=self._policy.http_max_concurrency,
        )
        transport = (
            self._transport
            if self._transport is not None
            else httpx.AsyncHTTPTransport(retries=0, limits=limits)
        )
        client = httpx.AsyncClient(
            base_url=self._base_url,
            headers=self._static_headers,
            auth=self._auth,
            timeout=timeout,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
            event_hooks={"request": [self._before_send_hook]},
        )
        client._cookies = _NoopCookies()
        self._client = client

    async def _close_httpx(self) -> None:
        client = self._client
        self._client = None
        if client is not None:
            await client.aclose()

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self._runner.finish_with(self._close_httpx)

    async def __aenter__(self) -> HttpClient:
        await self.start()
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def _read_bounded_response(self, response: httpx.Response) -> httpx.Response:
        max_bytes = self._max_response_bytes
        codings = _parse_content_encodings(response.headers)
        if len(codings) > 1 or any(coding not in {"gzip", "x-gzip", "deflate"} for coding in codings):
            raise DependencyError(
                DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE,
                UpstreamExecutionState.UNKNOWN,
                "上游返回了不支持的响应压缩编码。",
            )

        decompressor = _IncrementalDecompressor(codings[0]) if codings else None
        if decompressor is None:
            declared = _parse_declared_content_length(response.headers)
            if declared is not None and declared > max_bytes:
                raise DependencyError(
                    DependencyErrorCode.RESPONSE_TOO_LARGE,
                    UpstreamExecutionState.UNKNOWN,
                    "上游响应体超过允许的最大字节限制。",
                )

        if response.is_stream_consumed:
            body = response.content
            if len(body) > max_bytes:
                raise DependencyError(
                    DependencyErrorCode.RESPONSE_TOO_LARGE,
                    UpstreamExecutionState.UNKNOWN,
                    "上游响应体超过允许的最大字节限制。",
                )
        else:
            chunks: list[bytes] = []
            total_bytes = 0
            try:
                async for raw_chunk in response.aiter_raw():
                    if not raw_chunk:
                        continue
                    if decompressor is None:
                        if total_bytes + len(raw_chunk) > max_bytes:
                            raise DependencyError(
                                DependencyErrorCode.RESPONSE_TOO_LARGE,
                                UpstreamExecutionState.UNKNOWN,
                                "上游响应体超过允许的最大字节限制。",
                            )
                        chunks.append(raw_chunk)
                        total_bytes += len(raw_chunk)
                    else:
                        remaining_allowed = max_bytes - total_bytes
                        try:
                            piece, exceeded = decompressor.decompress(raw_chunk, remaining_allowed + 1)
                        except zlib.error:
                            raise DependencyError(
                                DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE,
                                UpstreamExecutionState.UNKNOWN,
                                "上游压缩响应体损坏，无法解压。",
                            ) from None
                        if exceeded or len(piece) > remaining_allowed:
                            raise DependencyError(
                                DependencyErrorCode.RESPONSE_TOO_LARGE,
                                UpstreamExecutionState.UNKNOWN,
                                "上游解压后响应体超过允许的最大字节限制。",
                            )
                        if piece:
                            chunks.append(piece)
                            total_bytes += len(piece)

                if decompressor is not None:
                    remaining_allowed = max_bytes - total_bytes
                    try:
                        tail = decompressor.flush()
                    except zlib.error:
                        raise DependencyError(
                            DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE,
                            UpstreamExecutionState.UNKNOWN,
                            "上游压缩响应体不完整，无法解压。",
                        ) from None
                    if len(tail) > remaining_allowed:
                        raise DependencyError(
                            DependencyErrorCode.RESPONSE_TOO_LARGE,
                            UpstreamExecutionState.UNKNOWN,
                            "上游解压后响应体超过允许的最大字节限制。",
                        )
                    if not decompressor.eof:
                        raise DependencyError(
                            DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE,
                            UpstreamExecutionState.UNKNOWN,
                            "上游压缩响应体不完整，无法解压。",
                        )
                    if tail:
                        chunks.append(tail)
                        total_bytes += len(tail)
            except DependencyError:
                raise
            except httpx.TimeoutException as exc:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_TIMEOUT,
                    UpstreamExecutionState.UNKNOWN,
                    "读取上游响应超时，执行结果未知。",
                ) from exc
            except httpx.DecodingError as exc:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE,
                    UpstreamExecutionState.UNKNOWN,
                    "读取上游压缩响应解码失败，执行结果未知。",
                ) from exc
            except httpx.HTTPError as exc:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
                    UpstreamExecutionState.UNKNOWN,
                    "读取上游响应失败，执行结果未知。",
                ) from exc

            body = b"".join(chunks)
        buffered_headers = httpx.Headers([
            (key, value)
            for key, value in response.headers.multi_items()
            if key.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
        ])
        buffered_headers["content-length"] = str(len(body))
        return httpx.Response(
            status_code=response.status_code,
            headers=buffered_headers,
            content=body,
            request=response.request,
            extensions=dict(response.extensions),
        )

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        headers: Mapping[str, str] | None = None,
        extensions: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        normalized_method = _validate_method(method)
        target_url = self._resolve_url(path)
        validated_params = _validate_params(params)
        validated_headers = _validate_call_headers(headers)
        if extensions is not None and not isinstance(extensions, Mapping):
            raise ValueError("extensions must be a mapping")
        request_extensions = dict(extensions) if extensions is not None else None

        ctx = current_integration_context()
        if ctx is not None and not ctx.active:
            raise RuntimeError("Integration call context is no longer active")

        client = self._client
        if client is None:
            if self._closed:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
                    UpstreamExecutionState.NOT_SENT,
                    "外部 HTTP 客户端已关闭，请求未发出。",
                )
            raise CapabilityNotReadyError(self._name)

        req = client.build_request(
            normalized_method,
            target_url,
            params=validated_params,
            json=json,
            headers=validated_headers,
            extensions=request_extensions,
        )
        if _origin(req.url) != self._origin:
            raise ValueError("HTTP request URL escaped fixed Origin")

        async def _before_send() -> None:
            # Run before_http AFTER acquiring the HTTP concurrency slot and immediately before send,
            # so concurrency rejection / queue timeout never consumes write permits or skips revocation checks.
            live_ctx = current_integration_context()
            if live_ctx is not None:
                if not live_ctx.active:
                    raise RuntimeError("Integration call context is no longer active")
                if live_ctx.before_http is not None:
                    await live_ctx.before_http(self, req)
                    if not live_ctx.active:
                        raise RuntimeError("Integration call context is no longer active")
                    if _origin(req.url) != self._origin:
                        raise ValueError("HTTP request URL escaped fixed Origin")

        wire_flag = [False]

        async def _execute() -> httpx.Response:
            active_client = self._client
            if active_client is None:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
                    UpstreamExecutionState.NOT_SENT,
                    "外部 HTTP 客户端未就绪，请求未发出。",
                )
            token = _current_wire_flag.set(wire_flag)
            try:
                response = await active_client.send(req, stream=True)
            except (httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_TIMEOUT,
                    UpstreamExecutionState.NOT_SENT,
                    "连接上游依赖超时，请求未发出。",
                ) from exc
            except httpx.ConnectError as exc:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_CONNECTION_FAILED,
                    UpstreamExecutionState.NOT_SENT,
                    "无法连接上游依赖，请求未发出。",
                ) from exc
            except httpx.TimeoutException as exc:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_TIMEOUT,
                    UpstreamExecutionState.UNKNOWN if wire_flag[0] else UpstreamExecutionState.NOT_SENT,
                    "上游 HTTP 请求超时，执行结果未知。" if wire_flag[0] else "请求尚未发出前已超时。",
                ) from exc
            except httpx.DecodingError as exc:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_INVALID_RESPONSE,
                    UpstreamExecutionState.UNKNOWN if wire_flag[0] else UpstreamExecutionState.NOT_SENT,
                    "上游 HTTP 响应解压失败，执行结果未知。" if wire_flag[0] else "请求尚未发出前解码异常。",
                ) from exc
            except httpx.HTTPError as exc:
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_UNAVAILABLE,
                    UpstreamExecutionState.UNKNOWN if wire_flag[0] else UpstreamExecutionState.NOT_SENT,
                    "上游 HTTP 通信异常，执行结果未知。" if wire_flag[0] else "请求尚未发出前通信异常。",
                ) from exc
            finally:
                _current_wire_flag.reset(token)
            try:
                return await self._read_bounded_response(response)
            finally:
                await response.aclose()

        try:
            return await self._runner.run_async(_execute, _pre_send=_before_send)
        except DependencyError as exc:
            if (
                exc.code is DependencyErrorCode.DEPENDENCY_TIMEOUT
                and exc.execution_state is UpstreamExecutionState.UNKNOWN
                and not wire_flag[0]
            ):
                raise DependencyError(
                    DependencyErrorCode.DEPENDENCY_TIMEOUT,
                    UpstreamExecutionState.NOT_SENT,
                    "请求尚未发出前已超时。",
                ) from None
            raise

    async def get(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        extensions: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        return await self.request("GET", path, params=params, headers=headers, extensions=extensions)

    async def post(
        self,
        path: str,
        *,
        params: Mapping[str, Any] | None = None,
        json: Any = None,
        headers: Mapping[str, str] | None = None,
        extensions: Mapping[str, Any] | None = None,
    ) -> httpx.Response:
        return await self.request(
            "POST",
            path,
            params=params,
            json=json,
            headers=headers,
            extensions=extensions,
        )


__all__ = [
    "ALLOWED_CALL_HEADERS",
    "CORRELATION_INVOCATION_ID_HEADER",
    "CORRELATION_RUN_ID_HEADER",
    "HttpClient",
]
