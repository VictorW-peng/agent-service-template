"""Light application routes, including the optional Xinjing navigation boundary."""
import asyncio
import re
from functools import partial
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from starlette.exceptions import HTTPException

from app.extensions import business_transaction
from . import management, schemas as s, service, xinjing, xinjing_schemas as xs
from .security import hash_password, token_hash
from .service import Access, Denied, transaction

Number = Annotated[int, Query(alias="pageNum", ge=1, le=2147483647)]
Size = Annotated[int, Query(alias="pageSize", ge=1, le=100)]
ERRORS = {
    400: ("invalid_request", "COMMON.INVALID_ARGUMENT", "请求参数无效"),
    401: ("unauthenticated", "AUTH.UNAUTHORIZED", "请重新登录"),
    403: ("permission_denied", "AUTH.FORBIDDEN", "无权执行该操作"),
    404: ("not_found", "COMMON.NOT_FOUND", "目标不存在"),
    409: ("conflict", "COMMON.CONFLICT", "记录已存在"),
    500: ("internal_error", "SYSTEM.INTERNAL_ERROR", "服务暂时不可用"),
}


def _failure(auth, status, code):
    default, business_code, message = ERRORS[status]
    if code == "invalid_credentials":
        message = "用户名或密码不正确。"
    elif code == "account_locked":
        message = "账户已暂时锁定"
    if auth:
        body = {"error": {"code": code or default, "message": message, "details": None}}
    else:
        body = {"code": status, "msg": message, "errorCode": business_code}
    return JSONResponse(body, status_code=status, headers={"WWW-Authenticate": "Bearer"} if status == 401 else None)


async def _validate(request, access, begin, expects_json):
    access.credentials(request.method, request.headers)
    if access.action in ("me", "changePassword"):
        await transaction(begin, access.lookup)
    elif access.action not in ("login", "logout"):
        # Reject before FastAPI reads or validates input and before password hashing.
        await transaction(begin, management.authorize, access)
    if "id" in request.path_params:
        raw = request.path_params["id"]
        if not re.fullmatch("[0-9]{1,19}", raw) or not 0 < int(raw) <= 9223372036854775807:
            raise Denied(400)
        request.path_params["id"] = access.target = int(raw)
    if access.action == "logout" and await request.body():
        raise Denied(400)
    if expects_json:
        types = request.headers.getlist("content-type")
        if len(types) != 1 or types[0].split(";")[0].strip().lower() != "application/json":
            raise Denied(400)


def _route(settings):
    class ApplicationRoute(APIRoute):
        def get_route_handler(self):
            handle = super().get_route_handler()

            async def application(request):
                access = Access(settings, self.operation_id)
                ids = request.headers.getlist("x-request-id")
                sensitive = [line.removeprefix("Bearer ") for line in request.headers.getlist("authorization")]
                sensitive.extend(part.partition("=")[2].strip() for line in request.headers.getlist("cookie")
                                 for part in line.split(";"))
                if (access.action != "linkXinjingIdentity"
                        and len(ids) == 1 and re.fullmatch("[A-Za-z0-9._-]{1,64}", ids[0])
                        and ids[0] not in sensitive):
                    access.request_id = ids[0]
                begin = partial(business_transaction, request)
                request.state.light = (begin, access)
                try:
                    await _validate(request, access, begin, self.body_field is not None)
                    response = await handle(request)
                except Exception as exc:
                    status, code = 500, None
                    if isinstance(exc, Denied):
                        status, code = exc.status, exc.code
                    elif isinstance(exc, RequestValidationError) or isinstance(exc, HTTPException) and exc.status_code == 400:
                        status = 400
                    if not await service.rejected(begin, access, status):
                        status, code = 500, None
                    response = _failure("auth" in self.tags, status, code)
                response.headers["X-Request-ID"] = access.request_id
                response.headers["Cache-Control"] = "no-store"
                return response

            return application

    return ApplicationRoute


def _me(conn, access):
    row = access.lookup(conn)
    user = service.profile(conn, row)
    access.record(conn)
    return s.Me(user=user, expires_in=service.remaining(row.expires_at))


async def _perform(request, body=None, number=1, size=10):
    begin, access = request.state.light
    if isinstance(body, s.CreateMember) and access.settings.xinjing is not None and body.username.startswith("xj-"):
        raise Denied(400)
    encoded = await asyncio.to_thread(hash_password, body.password) if isinstance(body, s.CreateMember) else None
    return await transaction(begin, management.perform, access, body, encoded, number, size)


def _cookie(settings, response, token, seconds):
    response.set_cookie(settings.cookie_name, token, path=settings.cookie_path, httponly=True, samesite="lax",
                        max_age=seconds if settings.cookie_persistent or not seconds else None,
                        secure=settings.environment == "production")


def build_router(settings):
    boundary = _route(settings)
    router = APIRouter(route_class=boundary)
    errors = {code: {"model": s.ApiError} for code in (400, 401, 403, 500)}
    missing = {404: {"model": s.ApiError}}
    conflict = {409: {"model": s.ApiError}}
    auth = APIRouter(prefix="/auth", tags=["auth"], route_class=boundary,
                     responses={code: {"model": s.AuthError} for code in errors})
    admin = APIRouter(prefix="/admin", tags=["admin"], route_class=boundary, responses=errors)

    @auth.post("/login", operation_id="login")
    async def login(body: s.LoginRequest, request: Request, response: Response) -> s.BrowserLogin | s.ApiLogin:
        begin, access = request.state.light
        token, user, seconds = await service.login(begin, access, body)
        if access.browser:
            _cookie(settings, response, token, seconds)
            return s.BrowserLogin(user=user, expires_in=seconds)
        return s.ApiLogin(user=user, expires_in=seconds, access_token=token, token_type="Bearer")

    @auth.get("/me", operation_id="me")
    async def current_user(request: Request) -> s.Me:
        begin, access = request.state.light
        return await transaction(begin, _me, access)

    @auth.post("/logout", operation_id="logout", status_code=204)
    async def logout(request: Request) -> Response:
        begin, access = request.state.light
        await transaction(begin, service.logout, access)
        response = Response(status_code=204)
        if access.browser:
            _cookie(settings, response, "", 0)
        return response

    @auth.put("/password", operation_id="changePassword", status_code=204)
    async def change_password(request: Request, body: s.PasswordChangeRequest) -> Response:
        begin, access = request.state.light
        await service.change_password(begin, access, body)
        return Response(status_code=204)

    @admin.get("/members", operation_id="members")
    async def members(request: Request, number: Number = 1, size: Size = 10) -> s.MemberPage:
        return await _perform(request, number=number, size=size)

    @admin.get("/members/role-options", operation_id="roleOptions")
    async def options(request: Request, number: Number = 1, size: Size = 10) -> s.RoleOptionPage:
        return await _perform(request, number=number, size=size)

    @admin.post("/members", operation_id="createMember", responses=conflict)
    async def create_member(request: Request, body: s.CreateMember) -> s.MemberResponse:
        return await _perform(request, body)

    @admin.put("/members/{id}/roles", operation_id="setRoles", responses=missing)
    async def set_roles(request: Request, id: s.ResourceId, body: s.SetRoles) -> s.MemberResponse:
        return await _perform(request, body)

    @admin.put("/members/{id}/status", operation_id="setStatus", responses=missing)
    async def set_status(request: Request, id: s.ResourceId, body: s.SetStatus) -> s.MemberResponse:
        return await _perform(request, body)

    @admin.get("/roles", operation_id="roles")
    async def roles(request: Request, number: Number = 1, size: Size = 10) -> s.RolePage:
        return await _perform(request, number=number, size=size)

    @admin.get("/permissions", operation_id="permissions")
    async def permissions(request: Request) -> s.PermissionResponse:
        return await _perform(request)

    @admin.post("/roles", operation_id="createRole", responses=conflict)
    async def create_role(request: Request, body: s.CreateRole) -> s.RoleResponse:
        return await _perform(request, body)

    @admin.put("/roles/{id}/permissions", operation_id="setPermissions", responses=missing)
    async def set_permissions(request: Request, id: s.ResourceId, body: s.SetPermissions) -> s.RoleResponse:
        return await _perform(request, body)

    router.include_router(auth)
    router.include_router(admin)
    if settings.xinjing is not None:
        router.include_router(build_xinjing_router(settings))

    if query := settings.query:
        if query.name in management.PERMISSION or query.name in {
                "login", "logout", "me", "changePassword", "linkXinjingIdentity", "xinjingEntry"}:
            raise ValueError("Reserved business operation")

        @router.get("/business/" + query.name, tags=["business"], operation_id=query.name,
                    response_model=query.response, responses=errors)
        async def business_query(request: Request):
            return await _perform(request)

    return router


def _navigation(request, access):
    headers = request.headers
    cookies = service.application_cookies(headers, access.settings.cookie_name)
    tickets = request.query_params.getlist("xj_token")
    if (
        request.scope["raw_path"] != b"/api/xinjing/entry"
        or "authorization" in headers or len(cookies) > 1
        or (cookies and not re.fullmatch(r"[A-Za-z0-9._~-]+", cookies[0]))
        or headers.getlist("sec-fetch-mode") not in ([], ["navigate"])
        or headers.getlist("sec-fetch-dest") not in ([], ["document"])
        or any("prefetch" in value.lower() or "prerender" in value.lower()
               for name in ("purpose", "sec-purpose", "x-moz") for value in headers.getlist(name))
        or len(tickets) != 1 or not 0 < len(tickets[0]) <= 8192
    ):
        raise Denied(400)
    if cookies:
        access.digest = token_hash(cookies[0])
    return tickets[0]


def build_xinjing_router(settings):
    router = APIRouter(tags=["xinjing"])
    admin = APIRouter(prefix="/admin/xinjing", route_class=_route(settings),
                      responses={code: {"model": s.ApiError} for code in (400, 401, 403, 500)})

    # Never let the automatic trailing-slash redirect copy the ticket into Location.
    @router.get("/xinjing/entry/", include_in_schema=False)
    @router.get(
        "/xinjing/entry", operation_id="xinjingEntry", status_code=303, response_class=Response,
        responses={303: {"description": "仅成功时签发 Cookie，跳转至固定落地页", "headers": {
            name: {"schema": {"type": "string"}}
            for name in ("Location", "Cache-Control", "Referrer-Policy", "Set-Cookie")
        }}},
        openapi_extra={"security": [], "parameters": [{
            "name": "xj_token", "in": "query", "required": True,
            "schema": {"type": "string", "minLength": 1, "maxLength": 8192},
        }]},
    )
    async def entry(request: Request):
        access = Access(settings, "xinjingEntry", browser=True)
        begin = partial(business_transaction, request)
        try:
            result, token, seconds = await xinjing.enter(begin, access, _navigation(request, access))
        except Exception as exc:
            await service.rejected(begin, access, exc.status if isinstance(exc, Denied) else 500)
            result, token, seconds = "error", None, 0
        base = settings.cookie_path.removesuffix("api")
        page = "app" if token else "login"
        response = Response(status_code=303, headers={
            "Location": f"{base}{page}#xj-{result}", "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer", "X-Request-ID": access.request_id,
        })
        if token:
            _cookie(settings, response, token, seconds)
        return response

    @admin.get("/identities", operation_id="xinjingIdentities", response_model_exclude_none=True)
    async def identities(
        request: Request, number: Number = 1, size: Size = 10,
        member_ids: Annotated[list[s.ResourceId] | None, Query(
            min_length=1, max_length=100, json_schema_extra={"uniqueItems": True},
        )] = None,
    ) -> xs.PendingPage | xs.SourcePage:
        begin, access = request.state.light
        if any(not re.fullmatch("[0-9]{1,19}", raw) for raw in request.query_params.getlist("member_ids")):
            raise Denied(400)
        return await transaction(begin, xinjing.page, access, number, size, member_ids)

    @admin.post("/identities", operation_id="linkXinjingIdentity", responses={409: {"model": s.ApiError}})
    async def link(request: Request, body: xs.LinkIdentity) -> s.MemberResponse:
        begin, access = request.state.light
        return await transaction(begin, xinjing.link, access, body)

    router.include_router(admin)
    return router
