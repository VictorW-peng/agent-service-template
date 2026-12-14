"""Run the same database initialization as FastAPI: python -m app.migrate."""

import asyncio
from pathlib import Path

from dotenv import load_dotenv

from .db.startup import postgres_database


async def main():
    load_dotenv(Path(__file__).resolve().parents[2] / ".env")
    async with postgres_database():
        pass


if __name__ == "__main__":
    asyncio.run(main())
