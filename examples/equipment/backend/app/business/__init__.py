from agentscope.app.storage import AgentData
from fastapi import APIRouter

from app.extensions import Branding, BusinessApp

equipment_router = APIRouter()


@equipment_router.get("/devices")
async def devices():
    return [
        {"workshop_id": "W01", "device_id": "A08", "name": "加工中心", "temperature": 86},
        {"workshop_id": "W01", "device_id": "B09", "name": "加工中心", "temperature": 89},
    ]


application = BusinessApp(
    AgentData(name="assistant", system_prompt="Answer in the user's language."),
    branding=Branding(name="设备分析助手", welcome="有什么可以帮你？"),
    router=equipment_router,
)
