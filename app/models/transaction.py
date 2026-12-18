import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, UUIDPk, str_enum
from app.models.chain import BlockchainNetwork, TokenRegistry
from app.models.enums import NotificationStatus, TxDirection, TxStatus

# uint256 needs up to 78 decimal digits. Amounts are always integer base units: never floats.
UINT256 = Numeric(78, 0)


class Transaction(UUIDPk, Timestamps, Base):
    """One on-chain transaction (network + hash). Chain-derived fields come only from chain data.

    A row in status CREATED is a prepared transfer (no hash yet). Its expected_* fields record
    what the user approved, and verification requires the on-chain transfer to match them.
    """

    __tablename__ = "transactions"

    network_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("blockchain_networks.id", ondelete="RESTRICT"), nullable=False
    )
    token_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("token_registry.id", ondelete="RESTRICT")
    )
    tx_hash: Mapped[str | None] = mapped_column(String(80))
    from_address: Mapped[str | None] = mapped_column(String(64))
    to_address: Mapped[str | None] = mapped_column(String(64))
    amount_raw: Mapped[int | None] = mapped_column(UINT256)
    block_number: Mapped[int | None] = mapped_column(BigInteger)
    block_hash: Mapped[str | None] = mapped_column(String(80))
    block_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    confirmations: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[TxStatus] = mapped_column(
        str_enum(TxStatus, "tx_status"), default=TxStatus.PENDING, nullable=False
    )
    failure_reason: Mapped[str | None] = mapped_column(Text)
    # Who told us about it, if a client submitted the hash (client data is never authoritative).
    submitted_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    submitted_wallet_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wallets.id", ondelete="SET NULL")
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    raw_receipt: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    first_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sender_nonce: Mapped[int | None] = mapped_column(BigInteger)
    # Prepared-transfer intent (what the user approved in the app).
    expected_from_address: Mapped[str | None] = mapped_column(String(64))
    expected_to_address: Mapped[str | None] = mapped_column(String(64))
    expected_amount_raw: Mapped[int | None] = mapped_column(UINT256)
    intent_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Optional Idempotency-Key from /prepare, and the response it produced (replayed on retry).
    idempotency_key: Mapped[str | None] = mapped_column(String(128))
    intent_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    discovered_by: Mapped[str] = mapped_column(
        String(16), nullable=False, default="client", server_default="client"
    )  # client / listener / replay

    network: Mapped[BlockchainNetwork] = relationship(lazy="joined")
    token: Mapped[TokenRegistry | None] = relationship(lazy="joined")

    __table_args__ = (
        UniqueConstraint("network_id", "tx_hash", name="uq_transactions_network_hash"),
        UniqueConstraint(
            "submitted_by_user_id", "idempotency_key", name="uq_transactions_idempotency"
        ),
        Index("ix_transactions_network_block", "network_id", "block_number"),
        Index("ix_transactions_status_checked", "status", "last_checked_at"),
        CheckConstraint("amount_raw IS NULL OR amount_raw >= 0", name="amount_non_negative"),
        CheckConstraint(
            "expected_amount_raw IS NULL OR expected_amount_raw > 0",
            name="expected_amount_positive",
        ),
        # Only prepared (or expired-unsubmitted) transfers may lack a hash.
        CheckConstraint(
            "tx_hash IS NOT NULL OR status IN ('CREATED', 'DROPPED')", name="hash_required"
        ),
    )


class TransactionEvent(UUIDPk, Base):
    """A decoded token Transfer event. (network, tx hash, log index) identifies it uniquely."""

    __tablename__ = "transaction_events"

    transaction_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    network_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("blockchain_networks.id", ondelete="RESTRICT"), nullable=False
    )
    token_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("token_registry.id", ondelete="RESTRICT"), nullable=False
    )
    tx_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    log_index: Mapped[int] = mapped_column(Integer, nullable=False)
    contract_address: Mapped[str] = mapped_column(String(64), nullable=False)
    from_address: Mapped[str] = mapped_column(String(64), nullable=False)
    to_address: Mapped[str] = mapped_column(String(64), nullable=False)
    amount_raw: Mapped[int] = mapped_column(UINT256, nullable=False)
    direction: Mapped[TxDirection | None] = mapped_column(str_enum(TxDirection, "tx_direction"))
    block_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    block_hash: Mapped[str] = mapped_column(String(80), nullable=False)
    raw_log: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # set on reorg
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "network_id", "tx_hash", "log_index", name="uq_transaction_events_identity"
        ),
        Index("ix_transaction_events_to", "network_id", "to_address"),
        Index("ix_transaction_events_from", "network_id", "from_address"),
        Index("ix_transaction_events_block", "network_id", "block_number"),
        CheckConstraint("amount_raw >= 0", name="amount_non_negative"),
    )


class TransactionStatusHistory(UUIDPk, Base):
    """Append-only: a database trigger rejects UPDATE and DELETE."""

    __tablename__ = "transaction_status_history"

    transaction_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transactions.id", ondelete="CASCADE"), index=True, nullable=False
    )
    from_status: Mapped[TxStatus | None] = mapped_column(str_enum(TxStatus, "history_from_status"))
    to_status: Mapped[TxStatus] = mapped_column(
        str_enum(TxStatus, "history_to_status"), nullable=False
    )
    reason: Mapped[str | None] = mapped_column(Text)
    block_number: Mapped[int | None] = mapped_column(BigInteger)
    confirmations: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Notification(UUIDPk, Timestamps, Base):
    __tablename__ = "notifications"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    transaction_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("transactions.id", ondelete="SET NULL")
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, nullable=False)
    delivery_status: Mapped[NotificationStatus] = mapped_column(
        str_enum(NotificationStatus, "notification_status"),
        default=NotificationStatus.PENDING,
        nullable=False,
    )
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
