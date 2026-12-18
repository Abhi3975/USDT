"""Import every model so Base.metadata is complete (Alembic relies on this)."""

from app.models.audit import AuditLog
from app.models.chain import BlockchainNetwork, IndexerCursor, TokenRegistry
from app.models.transaction import (
    Notification,
    Transaction,
    TransactionEvent,
    TransactionStatusHistory,
)
from app.models.user import DeviceSession, User, UserSession
from app.models.wallet import Wallet, WalletAddress, WalletChallenge

__all__ = [
    "AuditLog",
    "BlockchainNetwork",
    "DeviceSession",
    "IndexerCursor",
    "Notification",
    "TokenRegistry",
    "Transaction",
    "TransactionEvent",
    "TransactionStatusHistory",
    "User",
    "UserSession",
    "Wallet",
    "WalletAddress",
    "WalletChallenge",
]
