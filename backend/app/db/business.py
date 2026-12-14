"""Business-owned tables and the runtime permissions their application needs."""
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal

from sqlalchemy import MetaData
from sqlalchemy.dialects.postgresql import dialect

BUSINESS_ROOT = Path(__file__).resolve().parents[1] / "business"
RESERVED = dialect().identifier_preparer.reserved_words
CRUD = ("SELECT", "INSERT", "UPDATE", "DELETE")


def check_identifier(name, kind):
    if not isinstance(name, str) or not re.fullmatch("[a-z_][a-z_0-9]{0,62}", name) or name in RESERVED:
        raise ValueError(f"Invalid business {kind} identifier: {name}")


@dataclass(frozen=True)
class TableGrant:
    privileges: tuple[Literal["SELECT", "INSERT", "UPDATE", "DELETE"], ...]
    sequences: tuple[str, ...] = ()


@dataclass(frozen=True)
class BusinessSchema:
    name: str
    metadata: MetaData
    versions: Path
    grants: Mapping[str, TableGrant]

    def __post_init__(self):
        check_identifier(self.name, "schema")
        if self.name.startswith("pg_") or self.name in {"agent_app", "agentscope", "information_schema", "public"}:
            raise ValueError(f"Reserved business schema: {self.name}")
        if not isinstance(self.metadata, MetaData) or not isinstance(self.grants, Mapping):
            raise ValueError("Business database requires MetaData and a table grants mapping")
        for table in self.metadata.tables.values():
            check_identifier(table.name, "table")
            if table.schema != self.name or table.name == "alembic_version":
                raise ValueError(f"Invalid business table {table.fullname} for schema {self.name}")
            for column in table.columns:
                check_identifier(column.name, "column")
        for name, grant in self.grants.items():
            check_identifier(name, "grant table")
            table = self.metadata.tables.get(f"{self.name}.{name}")
            if table is None:
                raise ValueError(f"Unknown grant table {name}")
            if (not isinstance(grant, TableGrant) or not isinstance(grant.privileges, tuple)
                    or not isinstance(grant.sequences, tuple) or any(p not in CRUD for p in grant.privileges)):
                raise ValueError(f"Invalid privileges for {name}")
            for column in grant.sequences:
                if column not in {c.name for c in table.columns}:
                    raise ValueError(f"Unknown sequence column {name}.{column}")
        object.__setattr__(self, "grants", MappingProxyType(dict(self.grants)))
        if (not isinstance(self.versions, Path) or not self.versions.is_dir()
                or BUSINESS_ROOT not in self.versions.resolve().parents):
            raise ValueError(f"{self.name}.versions must be a directory in app/business")
