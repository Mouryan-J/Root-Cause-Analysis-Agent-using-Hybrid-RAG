"""Entry point for the analysis worker: ``python -m rootcause.worker``."""
import asyncio

from rootcause.jobs.worker import main

if __name__ == "__main__":
    asyncio.run(main())
