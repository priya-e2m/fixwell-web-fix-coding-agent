"""Standalone Railway worker process for the PostgreSQL-backed ticket queue."""

import asyncio

from .main import queue_worker


def main():
    asyncio.run(queue_worker())


if __name__ == "__main__":
    main()
