"""Periodic background jobs declared by feature modules (reminders, renewals, statement pulls).

Off unless GATEWAY_JOBS=true, so tests and one-off tools never start them. Exactly one gateway
process runs (see Dockerfile), so a job never runs twice at once.
"""

import asyncio
import logging
import os
from dataclasses import dataclass
from typing import Awaitable, Callable

log = logging.getLogger("gateway.jobs")


@dataclass(frozen=True)
class Job:
    name: str
    every_seconds: int
    run: Callable[[], Awaitable[None]]


_tasks: list[asyncio.Task] = []


async def _loop(job: Job):
    while True:
        try:
            await job.run()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # a failing job must not take the gateway down
            log.warning("job %s failed: %s", job.name, exc.__class__.__name__)
        await asyncio.sleep(job.every_seconds)


def start_jobs() -> None:
    if os.environ.get("GATEWAY_JOBS", "").lower() != "true" or _tasks:
        return
    from .routers import module_jobs
    for job in module_jobs():
        _tasks.append(asyncio.create_task(_loop(job), name=f"job:{job.name}"))


async def stop_jobs() -> None:
    for t in _tasks:
        t.cancel()
    await asyncio.gather(*_tasks, return_exceptions=True)
    _tasks.clear()
