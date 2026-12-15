"""A local maintenance service with a durable receipt per attempt."""
from uuid import uuid4

from sqlalchemy import Column, ForeignKey, MetaData, Table, Text, UniqueConstraint, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app.extensions import BusinessFailure, Run, TableGrant

from .devices import DeviceRef


metadata = MetaData(schema="equipment")
orders = Table(
    "work_orders", metadata,
    Column("order_id", Text, primary_key=True),
    Column("original_run_id", Text, nullable=False),
    Column("workshop_id", Text, nullable=False),
    Column("device_id", Text, nullable=False),
    Column("operation", Text, nullable=False),
    UniqueConstraint("original_run_id", "workshop_id", "device_id", "operation"),
)
attempts = Table(
    "order_attempts", metadata,
    Column("run_id", Text, primary_key=True),
    Column("order_id", Text, ForeignKey(orders.c.order_id), nullable=False),
)
order_grants = {table.name: TableGrant(("SELECT", "INSERT")) for table in (orders, attempts)}


class OrderUnconfirmed(BusinessFailure):
    code = "order_unconfirmed"
    public_message = "维修工单未确认，请核对后重试"


async def ensure_order(run: Run[DeviceRef]) -> str:
    ref = run.context
    if ref is None:
        raise ValueError("Maintenance requires a device")
    key = dict(original_run_id=run.original_run_id, workshop_id=ref.workshop_id,
               device_id=ref.device_id, operation="repair")
    lookup = select(orders.c.order_id).filter_by(**key)
    try:
        async with run.transaction() as conn:
            order_id = await conn.scalar(lookup)
            if order_id is None:
                create = insert(orders).values(order_id=str(uuid4()), **key)
                await conn.execute(create.on_conflict_do_nothing(index_elements=list(key)))
                order_id = (await conn.execute(lookup)).scalar_one()
            receipt = insert(attempts).values(run_id=run.run_id, order_id=order_id)
            await conn.execute(receipt.on_conflict_do_nothing(index_elements=["run_id"]))
        return order_id
    except (OSError, SQLAlchemyError) as exc:
        raise OrderUnconfirmed from exc
