"""Indexer bookkeeping: recent block hashes (reorg detection), balance snapshots and findings."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, DateTime, ForeignKey, Index, String, Text, func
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
