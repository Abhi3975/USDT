"""Indexer bookkeeping: recent block hashes (reorg detection), balance snapshots and findings."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, Timestamps, UUIDPk
from app.models.transaction import UINT256


class IndexerBlock(Base):
    """Hashes of recently processed blocks. A changed hash at a stored height means a reorg."""

    __tablename__ = "indexer_blocks"

    network_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("blockchain_networks.id", ondelete="CASCADE"), primary_key=True
    )
    indexer_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    block_number: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    block_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class BalanceSnapshot(Timestamps, Base):
    """Last reconciled final balance per (network, token, address)."""

    __tablename__ = "balance_snapshots"

    network_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("blockchain_networks.id", ondelete="CASCADE"), primary_key=True
    )
    token_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("token_registry.id", ondelete="CASCADE"), primary_key=True
    )
    address: Mapped[str] = mapped_column(String(64), primary_key=True)
    block_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    balance_raw: Mapped[int] = mapped_column(UINT256, nullable=False)


class ReconciliationFinding(UUIDPk, Timestamps, Base):
    """An on-chain balance change the indexed events could not explain."""

    __tablename__ = "reconciliation_findings"

    network_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("blockchain_networks.id", ondelete="CASCADE"), nullable=False
    )
    token_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("token_registry.id", ondelete="CASCADE"), nullable=False
    )
    address: Mapped[str] = mapped_column(String(64), nullable=False)
    from_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    to_block: Mapped[int] = mapped_column(BigInteger, nullable=False)
    chain_delta_raw: Mapped[int] = mapped_column(UINT256, nullable=False)  # signed, NUMERIC(78,0)
    indexed_delta_raw: Mapped[int] = mapped_column(UINT256, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)  # unexplained / replay_too_large
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="open")
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    resolution_note: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (Index("ix_reconciliation_findings_status", "status", "created_at"),)


class WorkerHeartbeat(Base):
    """Last sign of life from each background worker (one row per worker / network listener)."""

    __tablename__ = "worker_heartbeats"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)  # e.g. listener:tron-nile
    instance: Mapped[str] = mapped_column(String(128), nullable=False)  # host:pid
    last_beat_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)


class SystemAlert(UUIDPk, Base):
    """A monitoring condition. One open row per (code, subject); resolved rows are history."""

    __tablename__ = "system_alerts"

    code: Mapped[str] = mapped_column(String(64), nullable=False)
    subject: Mapped[str] = mapped_column(String(160), nullable=False)  # network, worker, account…
    severity: Mapped[str] = mapped_column(String(16), nullable=False)  # critical / warning / info
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index(
            "uq_system_alerts_open",
            "code",
            "subject",
            unique=True,
            postgresql_where=text("resolved_at IS NULL"),
        ),
        Index("ix_system_alerts_seen", "resolved_at", "last_seen_at"),
    )
