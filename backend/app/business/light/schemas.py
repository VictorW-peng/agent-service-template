# Adapted from PY1 python-backend-template/src/app/system/schemas.py
"""独立应用的 HTTP 输入、输出白名单。"""

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, WithJsonSchema


def _password(value: str) -> str:
    if not value.strip() or len(value.encode("utf-8")) > 72:
        raise ValueError("invalid password length")
    return value


def _unique[T](values: list[T]) -> list[T]:
    if len(values) != len(set(values)):
        raise ValueError("duplicate entries")
    return values


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]
Password = Annotated[
    str,
    Field(min_length=8, max_length=256, repr=False, description="非空白，最多 72 个 UTF-8 字节"),
    AfterValidator(_password),
]
ResourceId = Annotated[int, Field(ge=1, le=9223372036854775807)]
RoleIds = Annotated[
    list[ResourceId], Field(max_length=100, json_schema_extra={"uniqueItems": True}), AfterValidator(_unique)
]
Codes = Annotated[
    list[Annotated[str, Field(min_length=1)]],
    Field(json_schema_extra={"uniqueItems": True}),
    AfterValidator(_unique),
]


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class LoginRequest(Input):
    username: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
    password: Password


class PasswordChangeRequest(Input):
    old_password: Password
    new_password: Password


class PermissionUser(BaseModel):
    id: ResourceId
    username: str
    display_name: str
    roles: list[str]
    permissions: list[str] = Field(json_schema_extra={"uniqueItems": True})


class BrowserLogin(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user: PermissionUser
    expires_in: int = Field(ge=1)


class Me(BrowserLogin):
    pass


class ApiLogin(BrowserLogin):
    access_token: str = Field(repr=False)
    token_type: Literal["Bearer"]


class CreateMember(Input):
    username: Name
    display_name: Name
    password: Password
    role_ids: RoleIds = Field(min_length=1)


class SetRoles(Input):
    role_ids: RoleIds = Field(min_length=0)


class SetStatus(Input):
    enabled: bool


class SetPermissions(Input):
    permissions: Codes


class CreateRole(SetPermissions):
    key: str = Field(min_length=1, pattern=r"^[a-z][a-z0-9-]{0,99}$")
    name: Name


class RoleOption(BaseModel):
    id: ResourceId
    key: str
    name: str


class Role(RoleOption):
    permissions: list[str]
    read_only: bool


class Member(BaseModel):
    id: ResourceId
    username: str
    display_name: str
    enabled: bool
    roles: list[RoleOption]
    read_only: bool


class Permission(BaseModel):
    code: str
    label: str


class Item(BaseModel):
    id: ResourceId
    title: str
    description: str


class ExampleList(BaseModel):
    items: list[Item]


class Success(BaseModel):
    code: int
    msg: str


class Page(Success):
    total: int


class RolePage(Page):
    rows: list[Role]


class MemberPage(Page):
    rows: list[Member]


class RoleOptionPage(Page):
    rows: list[RoleOption]


class MemberResponse(Success):
    data: Member


class RoleResponse(Success):
    data: Role


class PermissionResponse(Success):
    data: list[Permission]


class ExampleResponse(Success):
    data: ExampleList


class ApiError(BaseModel):
    code: int
    msg: str
    errorCode: str


class AuthError(BaseModel):
    error: Annotated[
        dict,
        WithJsonSchema(
            {
                "type": "object",
                "properties": {"code": {"type": "string"}, "message": {"type": "string"}, "details": {}},
                "required": ["code", "message", "details"],
            }
        ),
    ]
