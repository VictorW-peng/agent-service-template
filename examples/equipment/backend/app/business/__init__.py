from agentscope.app.storage import AgentData

from app.extensions import Branding, BusinessApp, ContextPolicy

from .devices import DeviceRef, authorize_device, equipment_router
from .precheck import bind

application = BusinessApp(
    AgentData(name="assistant", system_prompt="Answer in the user's language."),
    branding=Branding(name="设备分析助手", welcome="有什么可以帮你？"),
    context=ContextPolicy(DeviceRef, authorize_device),
    bind=bind,
    router=equipment_router,
)
