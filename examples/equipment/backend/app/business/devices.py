from fastapi import APIRouter, Request
from pydantic import BaseModel, ConfigDict, Field


class DeviceRef(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True, str_strip_whitespace=True)
    workshop_id: str = Field(min_length=1)
    device_id: str = Field(min_length=1)


# The demo deployment grants access only to this simulated fleet.
fleet = {
    DeviceRef(workshop_id="W01", device_id="A08"): 86,
    DeviceRef(workshop_id="W01", device_id="B09"): 89,
}
equipment_router = APIRouter()


async def authorize_device(request: Request, ref: DeviceRef | None) -> None:
    if ref is not None and ref not in fleet:
        raise PermissionError


@equipment_router.get("/devices")
async def devices():
    return [
        {**ref.model_dump(), "name": "加工中心", "temperature": temperature}
        for ref, temperature in fleet.items()
    ]
