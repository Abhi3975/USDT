import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, UUIDPk, str_enum
from app.models.enums import ChainFamily, FinalityMode, TokenClassification


class BlockchainNetwork(UUIDPk, Timestamps, Base):
    __tablename__ = "blockchain_networks"

    key: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)  # e.g. "ethereum"
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    family: Mapped[ChainFamily] = mapped_column(
        str_enum(ChainFamily, "chain_family"), nullable=False
    )
    chain_id: Mapped[int | None] = mapped_column(BigInteger)  # EVM chain id; NULL for TRON
    is_testnet: Mapped[bool] = mapped_column(Boolean, nullable=False)
    native_symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    address_format: Mapped[str] = mapped_column(String(32), nullable=False)  # evm_hex / tron_base58
    finality_mode: Mapped[FinalityMode] = mapped_column(
        str_enum(FinalityMode, "finality_mode"), nullable=False
    )
    confirmations_required: Mapped[int] = mapped_column(Integer, nullable=False)
    explorer_url: Mapped[str | None] = mapped_column(String(200))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    __table_args__ = (
        CheckConstraint("confirmations_required >= 1", name="confirmations_positive"),
    )


class TokenRegistry(UUIDPk, Timestamps, Base):
    """Allowlist of token contracts. A token is never trusted by its name or symbol."""

    __tablename__ = "token_registry"

    network_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("blockchain_networks.id", ondelete="RESTRICT"), nullable=False
    )
    contract_address: Mapped[str] = mapped_column(String(64), nullable=False)
    symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    decimals: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    classification: Mapped[TokenClassification] = mapped_column(
        str_enum(TokenClassification, "token_classification"), nullable=False
    )
    issuer: Mapped[str] = mapped_column(String(100), nullable=False)
    verification_source: Mapped[str | None] = mapped_column(Text)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verified_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)

    network: Mapped[BlockchainNetwork] = relationship(lazy="joined")

    __table_args__ = (
        UniqueConstraint(
            "network_id", "contract_address", name="uq_token_registry_network_contract"
        ),
        CheckConstraint("decimals BETWEEN 0 AND 36", name="decimals_range"),
        # An entry can only be switched on once its verification is recorded.
        CheckConstraint(
            "NOT enabled OR (verified_at IS NOT NULL AND verification_source IS NOT NULL)",
            name="enabled_requires_verification",
        ),
    )


class IndexerCursor(Timestamps, Base):
    """Last block each indexer has fully processed, so it resumes exactly after a restart."""

    __tablename__ = "indexer_cursors"

    network_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("blockchain_networks.id", ondelete="CASCADE"), primary_key=True
    )
    indexer_name: Mapped[str] = mapped_column(String(64), primary_key=True)
    last_block_number: Mapped[int] = mapped_column(BigInteger, nullable=False)
    last_block_hash: Mapped[str | None] = mapped_column(String(80))
