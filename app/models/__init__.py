"""Import every model so Base.metadata is complete (Alembic relies on this)."""

from app.models.audit import AuditLog
from app.models.chain import BlockchainNetwork, IndexerCursor, TokenRegistry
from app.models.indexer import (
    BalanceSnapshot,
    IndexerBlock,
    ReconciliationFinding,
    SystemAlert,
    WorkerHeartbeat,
)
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
    "BalanceSnapshot",
    "BlockchainNetwork",
    "DeviceSession",
    "IndexerBlock",
    "IndexerCursor",
    "Notification",
    "ReconciliationFinding",
    "SystemAlert",
    "TokenRegistry",
    "Transaction",
    "TransactionEvent",
    "TransactionStatusHistory",
    "User",
    "UserSession",
    "Wallet",
    "WalletAddress",
    "WalletChallenge",
    "WorkerHeartbeat",
]
