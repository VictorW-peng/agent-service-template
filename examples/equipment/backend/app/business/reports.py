from fastapi import HTTPException, Request
from sqlalchemy import Column, ForeignKey, Table, Text, select
from sqlalchemy.exc import SQLAlchemyError

from app.extensions import BusinessFailure, Run, business_transaction

from .devices import DeviceRef, authorize_device, equipment_router
from .orders import ensure_order, metadata

reports = Table(
    "reports", metadata,
    Column("run_id", Text, primary_key=True),
    Column("original_run_id", Text, nullable=False),
    Column("session_id", Text, nullable=False),
    Column("workshop_id", Text, nullable=False),
    Column("device_id", Text, nullable=False),
    Column("answer", Text, nullable=False),
    Column("order_id", Text, ForeignKey("equipment.work_orders.order_id")),
)


class ArchiveUnconfirmed(BusinessFailure):
    code = "archive_unconfirmed"
    public_message = "报告归档未确认，请核对后重试"


async def archive(run: Run[DeviceRef], answer: str):
    order_id = await ensure_order(run) if run.input in ("请报修", "报修") else None
    try:
        async with run.transaction() as conn:
            await conn.execute(reports.insert().values(
                run_id=run.run_id, original_run_id=run.original_run_id,
                session_id=run.session_id, **run.context.model_dump(), answer=answer, order_id=order_id,
            ))
    except (OSError, SQLAlchemyError) as exc:
        raise ArchiveUnconfirmed from exc


@equipment_router.get("/reports/{run_id}")
async def report(request: Request, run_id: str):
    async with business_transaction(request) as conn:
        row = (await conn.execute(select(reports).filter_by(run_id=run_id))).mappings().one_or_none()
    if row is None:
        raise HTTPException(404, "报告不存在")
    try:
        await authorize_device(request, DeviceRef(workshop_id=row.workshop_id, device_id=row.device_id))
    except PermissionError:
        raise HTTPException(403, "无权访问该设备报告") from None
    return dict(row)
