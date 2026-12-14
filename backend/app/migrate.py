"""Run the same database initialization as FastAPI: python -m app.migrate."""

import asyncio
from pathlib import Path

from dotenv import load_dotenv

from .db.startup import postgres_database


async def main():
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    from .bootstrap import application
    async with postgres_database(application.database):
        pass


if __name__ == "__main__":
    asyncio.run(main())
