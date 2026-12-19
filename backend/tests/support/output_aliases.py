"""Aliases whose forward references exist only in their defining module."""
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class SourceRow(BaseModel):
    count: int


class StrictSourceRow(SourceRow):
    model_config = ConfigDict(strict=True, extra="forbid")


type SharedRows = list["SourceRow"]
type StrictSharedRows = list["StrictSourceRow"]
LooseMap = Annotated[dict[str, int], Field(strict=False)]
type SharedMaps = list["LooseMap"]
