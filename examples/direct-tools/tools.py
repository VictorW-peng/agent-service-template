"""Copy into app/business/tools.py and replace the two SDK stand-ins."""
import os

import httpx

from app.extensions import ReadOnly, direct_tool


def samples_http() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=os.environ["SAMPLES_BASE_URL"],
        headers={"Authorization": os.environ["SAMPLES_AUTH"]},
    )


def public_status(record):
    return {"status": record["status"]}


@direct_tool(operation=ReadOnly(), http=samples_http, timeout=8, public_result=public_status)
async def query_sample(client: httpx.AsyncClient, /, sample_id: str) -> dict:
    """查询样品状态。"""
    response = await client.get("/samples", params={"id": sample_id})
    response.raise_for_status()
    return response.json()


class SampleSDK:
    def read(self, sample_id):
        return {"id": sample_id, "status": "ready", "internal": "demo"}

    async def read_async(self, sample_id):
        return {"id": sample_id, "status": "ready", "internal": "demo"}


sdk = SampleSDK()


@direct_tool(operation=ReadOnly(), public_result=public_status)
def query_sync(sample_id: str) -> dict:
    """通过同步 SDK 查询样品。"""
    return sdk.read(sample_id)


@direct_tool(operation=ReadOnly(), public_result=public_status)
async def query_async(sample_id: str) -> dict:
    """通过异步 SDK 查询样品。"""
    return await sdk.read_async(sample_id)
