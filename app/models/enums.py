from enum import StrEnum


class UserRole(StrEnum):
    USER = "user"
    ADMIN = "admin"


class UserStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class ChainFamily(StrEnum):
    EVM = "evm"
    TRON = "tron"


class FinalityMode(StrEnum):
    CONFIRMATIONS = "confirmations"  # N blocks on top of the inclusion block
    FINALIZED_TAG = "finalized_tag"  # the chain's "finalized" block tag (Ethereum PoS)
    SOLIDIFIED = "solidified"  # TRON solidified blocks


class WalletType(StrEnum):
    CONNECTED = "connected"  # an existing external wallet (WalletConnect, TronLink, ...)
    CREATED = "created"  # created on the user's device by the app


class WalletStatus(StrEnum):
    ACTIVE = "active"
    DISCONNECTED = "disconnected"


class AddressVerification(StrEnum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"


class TokenClassification(StrEnum):
    TETHER_ISSUED = "tether_issued"  # issued directly by Tether
    BRIDGED_PEGGED = "bridged_pegged"  # a pegged/bridged representation, NOT issued by Tether
    TEST_TOKEN = "test_token"  # noqa: S105  (testnet asset with no real value, not a secret)


class TxStatus(StrEnum):
    CREATED = "CREATED"
    PENDING = "PENDING"
    CONFIRMED = "CONFIRMED"
    FINALIZED = "FINALIZED"
    FAILED = "FAILED"
    REPLACED = "REPLACED"
    DROPPED = "DROPPED"


class TxDirection(StrEnum):
    OUTGOING = "outgoing"
    INCOMING = "incoming"


class NotificationStatus(StrEnum):
    PENDING = "pending"
    SENT = "sent"
    FAILED = "failed"
