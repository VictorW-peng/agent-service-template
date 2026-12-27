# Adapted from PY1 python-backend-template/src/app/system/tooling.py
"""网页和受限查询共用的工装示例。"""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Tooling:
    id: int
    name: str
    area: str
    status: str
    owner: str


def ledger() -> list[Tooling]:
    return [
        Tooling(1, "晶圆载具定位治具", "一号洁净间 A 区", "在用", "周琳"),
        Tooling(2, "封装引线框架压块", "封装车间 B 区", "备用", "陈宇"),
        Tooling(3, "测试插座校准治具", "测试中心 C 区", "校准中", "李珊"),
    ]
