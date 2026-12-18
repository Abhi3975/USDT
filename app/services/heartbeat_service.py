"""Worker heartbeats: each background worker records when it last completed a pass."""

import os
import socket
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.core.security import utcnow
from app.db.session import get_sessionmaker
from app.models import WorkerHeartbeat

INSTANCE = f"{socket.gethostname()[:100]}:{os.getpid()}"


async def beat(name: str, details: dict[str, Any] | None = None) -> None:
    async with get_sessionmaker()() as db:
        stmt = pg_insert(WorkerHeartbeat).values(
            name=name, instance=INSTANCE, last_beat_at=utcnow(), details=details or {}
        )
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=["name"],
                set_={
                    "instance": stmt.excluded.instance,
                    "last_beat_at": stmt.excluded.last_beat_at,
                    "details": stmt.excluded.details,
                },
            )
        )
        await db.commit()


async def all_beats(db) -> dict[str, WorkerHeartbeat]:
    return {h.name: h for h in await db.scalars(select(WorkerHeartbeat))}


def age_seconds(at: datetime | None, now: datetime | None = None) -> float | None:
    if at is None:
        return None
    return max(0.0, ((now or utcnow()) - at).total_seconds())
