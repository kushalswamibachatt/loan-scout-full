"""In-process registry of running background jobs, keyed by job_id.

Lets POST /admin/jobs/{job_id}/cancel reach the live asyncio.Task and cancel it.
Same contract as partner-recommender's task_registry: a job only appears here on the
pod that started it, so a cancel on another pod returns "not on this pod" (handled by
the router), not a false success.
"""

from __future__ import annotations

import asyncio

_tasks: dict[str, asyncio.Task] = {}


def register(job_id: str, task: asyncio.Task) -> None:
    _tasks[job_id] = task


def deregister(job_id: str) -> None:
    _tasks.pop(job_id, None)


def cancel(job_id: str) -> bool:
    """Request cancellation of a running job. Returns True if a live task was found and
    cancelled, False otherwise (unknown here, or already finished)."""
    task = _tasks.get(job_id)
    if task and not task.done():
        task.cancel()
        return True
    return False


def is_running(job_id: str) -> bool:
    task = _tasks.get(job_id)
    return bool(task and not task.done())
