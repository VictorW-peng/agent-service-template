from dataclasses import replace
from functools import partial
from pathlib import Path

from agentscope.app.storage import AgentData

from app.extensions import Branding, BusinessApp, BusinessSchema, ContextPolicy, Run, TableGrant

from . import precheck
from .devices import DeviceRef, authorize_device, equipment_router
from .orders import metadata, order_grants
from .reports import archive, reports

root = Path(__file__).parent


def bind(run: Run[DeviceRef]):
    hooks = precheck.bind(run)
    return replace(hooks, after_saved=partial(archive, run)) if run.context else hooks


application = BusinessApp(
    AgentData(name="assistant", system_prompt=(root / "prompt.md").read_text(encoding="utf-8")),
    branding=Branding(name="设备分析助手", welcome="有什么可以帮你？"),
    context=ContextPolicy(DeviceRef, authorize_device),
    bind=bind,
    router=equipment_router,
    database=BusinessSchema("equipment", metadata, root / "db" / "versions",
                            {**order_grants, reports.name: TableGrant(("SELECT", "INSERT"))}),
)
