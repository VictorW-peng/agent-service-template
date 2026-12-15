"""Run the same database initialization as FastAPI: python -m app.migrate."""

import asyncio

from .bootstrap import migrate


if __name__ == "__main__":
    asyncio.run(migrate())
