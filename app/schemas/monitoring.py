import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel

from app.schemas.chain import NetworkHealth


class AlertOut(BaseModel):
    id: uuid.UUID
    code: str
    subject: str
    severity: str
    message: str
    details: dict[str, Any] | None
    first_seen_at: datetime
    last_seen_at: datetime
    resolved_at: datetime | None


class WorkerOut(BaseModel):
    name: str
    instance: str
    last_beat_at: datetime
    age_seconds: float
    details: dict[str, Any] | None


class Backlog(BaseModel):
    pending: int
    pending_oldest_seconds: float | None
    confirmed_awaiting_finality: int
    prepared_open: int
    notifications_undelivered: int


class SystemStatus(BaseModel):
    status: str  # ok / warning / critical (worst open alert)
    checked_at: datetime
    networks: list[NetworkHealth]
    workers: list[WorkerOut]
    backlog: Backlog
    transactions_by_status: dict[str, int]
    reconciliation_findings_open: int
    alerts: list[AlertOut]
