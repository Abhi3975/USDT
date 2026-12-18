import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, Timestamps, UUIDPk, str_enum
from app.models.chain import BlockchainNetwork
from app.models.enums import AddressVerification, WalletStatus, WalletType


class Wallet(UUIDPk, Timestamps, Base):
    """A user's wallet. Holds public data only: never private keys or recovery phrases."""

    __tablename__ = "wallets"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    wallet_type: Mapped[WalletType] = mapped_column(
        str_enum(WalletType, "wallet_type"), nullable=False
    )
    label: Mapped[str | None] = mapped_column(String(100))
    provider: Mapped[str | None] = mapped_column(
        String(64)
    )  # walletconnect / tronlink / in_app ...
    status: Mapped[WalletStatus] = mapped_column(
        str_enum(WalletStatus, "wallet_status"), default=WalletStatus.ACTIVE, nullable=False
    )
    disconnected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    addresses: Mapped[list["WalletAddress"]] = relationship(
        back_populates="wallet", lazy="selectin", cascade="all, delete-orphan"
    )


class WalletAddress(UUIDPk, Timestamps, Base):
    __tablename__ = "wallet_addresses"

    wallet_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("wallets.id", ondelete="CASCADE"), nullable=False
    )
    network_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("blockchain_networks.id", ondelete="RESTRICT"), nullable=False
    )
    address: Mapped[str] = mapped_column(String(64), nullable=False)
    verification_status: Mapped[AddressVerification] = mapped_column(
        str_enum(AddressVerification, "address_verification"),
        default=AddressVerification.UNVERIFIED,
        nullable=False,
    )
    verification_method: Mapped[str | None] = mapped_column(String(32))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    wallet: Mapped[Wallet] = relationship(back_populates="addresses")
    network: Mapped[BlockchainNetwork] = relationship(lazy="joined")

    __table_args__ = (
        UniqueConstraint("wallet_id", "network_id", name="uq_wallet_addresses_wallet_network"),
        # Indexers look up incoming transfers by (network, address).
        Index("ix_wallet_addresses_network_address", "network_id", "address"),
    )


class WalletChallenge(UUIDPk, Timestamps, Base):
    """One-time, expiring, domain-bound message the user signs to prove they own an address."""

    __tablename__ = "wallet_challenges"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    wallet_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("wallets.id", ondelete="CASCADE")
    )
    network_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("blockchain_networks.id", ondelete="CASCADE"), nullable=False
    )
    address: Mapped[str] = mapped_column(String(64), nullable=False)
    wallet_type: Mapped[WalletType] = mapped_column(
        str_enum(WalletType, "challenge_wallet_type"), nullable=False
    )
    label: Mapped[str | None] = mapped_column(String(100))
    provider: Mapped[str | None] = mapped_column(String(64))
    nonce: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    network: Mapped[BlockchainNetwork] = relationship(lazy="joined")
