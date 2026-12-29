"""Project-owned read-only example. The light application checks identity and records access."""
from pydantic import BaseModel

from .foundation_client import TOOLING_SCOPE
from .light import ledger
from .light.schemas import ResourceId, Success
from .light.settings import BusinessQuery

SOURCE = ("local", "app.business.tooling", "list_in_use_tooling")


class Item(BaseModel):
    id: ResourceId
    title: str
    description: str


class ExampleList(BaseModel):
    items: list[Item]


class ExampleResponse(Success):
    data: ExampleList


def example():
    return ExampleList(items=[
        Item(id=r.id, title=r.name, description=f"{r.area} · {r.status} · {r.owner}") for r in ledger.ledger()
    ])


def in_use():
    return [{"id": t.id, "name": t.name} for t in ledger.ledger() if t.status == "在用"]


def allows(target):
    run = target["run_id"]
    if target == dict(kind="tool", source=SOURCE, initiator="model", arguments={}, run_id=run):
        return True
    return target == dict(kind="reuse", source=("tool", *SOURCE), initiator="model",
                          scope_ref=TOOLING_SCOPE, run_id=run, origin_run_id=target.get("origin_run_id"))


query = BusinessQuery(name="example", permission="business:example:query", label="查看示例业务",
                      response=ExampleResponse, read=example, tool_result=in_use, allows=allows)
