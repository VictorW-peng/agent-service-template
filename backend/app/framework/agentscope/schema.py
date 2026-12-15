"""AgentScope-owned migration history and SQL metadata."""
from dataclasses import dataclass
from importlib.metadata import distribution
from pathlib import Path

from agentscope.app.storage._sql._tables import _Base
from sqlalchemy import MetaData


@dataclass(frozen=True)
class SDKSchema:
    versions: Path
    metadata: MetaData


def sdk_schema() -> SDKSchema:
    versions = distribution("agentscope").locate_file("agentscope/app/storage/_sql/_alembic/versions")
    return SDKSchema(Path(versions), _Base.metadata)
