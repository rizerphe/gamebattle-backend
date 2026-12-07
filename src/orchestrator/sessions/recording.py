"""Recording length for replay links: elapsed time of the last terminal event.

A finished session's length never changes, so it is cached for the life of the
process. Lookups run as their own tasks and are shared between requests: if a
slow request is cancelled or retried, the work already done is kept.
"""

import asyncio
from collections.abc import Iterable
from dataclasses import replace
from uuid import UUID

from orchestrator.sessions.models import Session
from orchestrator.terminal_client import Terminals

_LIMIT = 16

_finished: dict[UUID, float] = {}
_inflight: dict[UUID, asyncio.Task[float]] = {}
_semaphore: asyncio.Semaphore | None = None


def _limit() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(_LIMIT)
    return _semaphore


async def _lookup(terminals: Terminals, session_id: UUID) -> float:
    try:
        async with _limit():
            seconds, finished = await terminals.duration(str(session_id))
        if finished:
            _finished[session_id] = seconds
        return seconds
    finally:
        _inflight.pop(session_id, None)


async def recording_seconds(terminals: Terminals, session: Session) -> float:
    cached = _finished.get(session.id)
    if cached is not None:
        return cached
    task = _inflight.get(session.id)
    if task is None:
        task = asyncio.create_task(_lookup(terminals, session.id))
        _inflight[session.id] = task
    # Shielded so a cancelled request does not cancel the shared lookup.
    return await asyncio.shield(task)


async def enrich_session(terminals: Terminals, session: Session) -> Session:
    seconds = await recording_seconds(terminals, session)
    return replace(session, recording_seconds=seconds)


async def enrich_sessions(
    terminals: Terminals,
    sessions: Iterable[Session],
) -> list[Session]:
    items = list(sessions)
    if not items:
        return []
    return list(
        await asyncio.gather(*(enrich_session(terminals, session) for session in items))
    )


async def gather_limited(coroutines: list, limit: int = 16) -> list:
    """Like asyncio.gather, but with bounded concurrency so the HTTP pool isn't exhausted."""
    semaphore = asyncio.Semaphore(limit)

    async def run(coroutine):
        async with semaphore:
            return await coroutine

    return list(await asyncio.gather(*(run(c) for c in coroutines)))
