"""Transaction verification engine (spec §5).

A hash, screenshot, client callback or explorer link is never proof. Status changes only from
what the chain itself returns: execution result, decoded Transfer events of an approved contract,
sender / recipient / amount, block inclusion, and the network's finality policy.

Status model
    CREATED   -> prepared transfer, not broadcast (no hash)
    PENDING   -> hash known, not yet in a canonical block (also after a reorg removes it)
    CONFIRMED -> in a canonical block, executed successfully, approved transfer matches
    FINALIZED -> CONFIRMED and the finality policy is met (terminal)
    FAILED    -> reverted, or no matching approved-token transfer
    REPLACED  -> another transaction with the same sender nonce was mined (EVM)
    DROPPED   -> never seen by the chain within the drop window, or an intent expired unsubmitted
"""

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.chains.registry import get_adapter
from app.chains.rpc import ChainCallError, ChainUnavailableError
from app.chains.types import TransferLog, TxObservation
from app.core.config import get_settings
from app.core.errors import AppError
from app.models import (
    BlockchainNetwork,
    Notification,
    TokenRegistry,
    Transaction,
    TransactionEvent,
    TransactionStatusHistory,
    Wallet,
    WalletAddress,
)
from app.models.enums import AddressVerification, ChainFamily, TxStatus, WalletStatus
from app.services.balance_service import chain_error

log = logging.getLogger(__name__)

TERMINAL = {TxStatus.FINALIZED}
NOTIFY = {
    TxStatus.CONFIRMED,
    TxStatus.FINALIZED,
    TxStatus.FAILED,
    TxStatus.DROPPED,
    TxStatus.REPLACED,
}
_EVM_HASH = re.compile(r"^0x[0-9a-fA-F]{64}$")
_TRON_HASH = re.compile(r"^(0x)?[0-9a-fA-F]{64}$")


def now_utc() -> datetime:
    return datetime.now(UTC)


def normalize_tx_hash(family: ChainFamily, value: str) -> str:
    v = value.strip()
    if family == ChainFamily.EVM:
        if not _EVM_HASH.match(v):
            raise AppError(
                "invalid_tx_hash", "EVM transaction hashes are 0x + 64 hex characters", 422
            )
        return v.lower()
    if not _TRON_HASH.match(v):
        raise AppError("invalid_tx_hash", "TRON transaction ids are 64 hex characters", 422)
    return v.lower().removeprefix("0x")


async def approved_token_map(
    db: AsyncSession, network: BlockchainNetwork
) -> dict[str, TokenRegistry]:
    rows = await db.scalars(
        select(TokenRegistry).where(
            TokenRegistry.network_id == network.id, TokenRegistry.enabled.is_(True)
        )
    )
    return {t.contract_address: t for t in rows}


def _owned_addresses_query():
    """Addresses whose ownership was proven by signature, on wallets that are still active.

    Only these count: registering someone else's address (unverified) must not reveal anything.
    """
    return (
        select(WalletAddress.address)
        .join(Wallet)
        .where(
            Wallet.status == WalletStatus.ACTIVE,
            WalletAddress.verification_status == AddressVerification.VERIFIED,
        )
    )


async def user_addresses(db: AsyncSession, user_id: uuid.UUID, network_id: uuid.UUID) -> set[str]:
    rows = await db.scalars(
        _owned_addresses_query().where(
            Wallet.user_id == user_id, WalletAddress.network_id == network_id
        )
    )
    return set(rows)


async def watched_addresses(db: AsyncSession, network_id: uuid.UUID) -> set[str]:
    """Every proven address on a network: what the listeners monitor."""
    rows = await db.scalars(_owned_addresses_query().where(WalletAddress.network_id == network_id))
    return set(rows)


async def wallet_address_on(
    db: AsyncSession, wallet_id: uuid.UUID | None, network_id: uuid.UUID
) -> str | None:
    if wallet_id is None:
        return None
    return await db.scalar(
        select(WalletAddress.address).where(
            WalletAddress.wallet_id == wallet_id, WalletAddress.network_id == network_id
        )
    )


def _transition(
    db: AsyncSession, tx: Transaction, new: TxStatus, reason: str, obs: TxObservation | None = None
) -> None:
    old = tx.status
    if old == new:
        return
    tx.status = new
    db.add(
        TransactionStatusHistory(
            transaction_id=tx.id,
            from_status=old,
            to_status=new,
            reason=reason[:500],
            block_number=obs.block.number if obs and obs.block else None,
            confirmations=obs.confirmations if obs else None,
        )
    )
    if new in NOTIFY and tx.submitted_by_user_id is not None:
        db.add(
            Notification(
                user_id=tx.submitted_by_user_id,
                type=f"transaction.{new.value.lower()}",
                transaction_id=tx.id,
                payload={"network": tx.network.key, "tx_hash": tx.tx_hash, "reason": reason[:200]},
            )
        )
    log.info("tx %s %s: %s -> %s (%s)", tx.network.key, tx.tx_hash, old, new, reason)


async def _remove_events(db: AsyncSession, tx: Transaction, when: datetime) -> None:
    await db.execute(
        update(TransactionEvent)
        .where(TransactionEvent.transaction_id == tx.id, TransactionEvent.removed_at.is_(None))
        .values(removed_at=when)
    )


async def _upsert_events(
    db: AsyncSession,
    tx: Transaction,
    transfers: list[TransferLog],
    tokens: dict[str, TokenRegistry],
    obs: TxObservation,
) -> None:
    """Idempotent: (network, tx hash, log index) is unique. A re-mined event is updated in place."""
    assert obs.block is not None
    for t in transfers:
        stmt = pg_insert(TransactionEvent).values(
            id=uuid.uuid4(),
            transaction_id=tx.id,
            network_id=tx.network_id,
            token_id=tokens[t.contract].id,
            tx_hash=tx.tx_hash,
            log_index=t.log_index,
            contract_address=t.contract,
            from_address=t.from_address,
            to_address=t.to_address,
            amount_raw=t.amount,
            block_number=obs.block.number,
            block_hash=obs.block.hash,
            raw_log=t.raw,
        )
        stmt = stmt.on_conflict_do_update(
            constraint="uq_transaction_events_identity",
            set_={
                "block_number": stmt.excluded.block_number,
                "block_hash": stmt.excluded.block_hash,
                "removed_at": None,
                "transaction_id": tx.id,
            },
        )
        await db.execute(stmt)


def _select_primary(
    tx: Transaction, approved: list[TransferLog], wallet_address: str | None, watched: set[str]
) -> tuple[TransferLog | None, str]:
    if tx.expected_amount_raw is not None and tx.token is not None:
        for t in approved:
            if (
                t.contract == tx.token.contract_address
                and t.from_address == tx.expected_from_address
                and t.to_address == tx.expected_to_address
                and t.amount == int(tx.expected_amount_raw)
            ):
                return t, ""
        return None, (
            "on-chain transfer does not match the prepared transfer "
            f"({tx.expected_amount_raw} base units from {tx.expected_from_address} "
            f"to {tx.expected_to_address})"
        )
    if wallet_address:
        mine = [t for t in approved if t.from_address == wallet_address] or [
            t for t in approved if t.to_address == wallet_address
        ]
        if mine:
            return mine[0], ""
        return None, "no approved token transfer in this transaction involves the submitting wallet"
    # Found by a listener: describe it by the transfer that touches a monitored address.
    ours = [t for t in approved if t.from_address in watched or t.to_address in watched]
    return (ours or approved)[0], ""


def _summary_amount(tx: Transaction, primary: TransferLog, approved: list[TransferLog]) -> int:
    """The summary amount: everything this token moved from the primary sender to its recipient.

    One transaction can carry several approved transfers between the same two addresses (a batch
    or a contract paying out in parts). Showing only the first would understate what arrived. A
    prepared transfer is a single transfer() call, so its amount stays the exact matched value.
    """
    if tx.expected_amount_raw is not None:
        return primary.amount
    return sum(
        t.amount
        for t in approved
        if t.contract == primary.contract
        and t.from_address == primary.from_address
        and t.to_address == primary.to_address
    )


def _drop_after(network: BlockchainNetwork) -> timedelta:
    s = get_settings()
    secs = (
        s.drop_after_seconds_evm if network.family == ChainFamily.EVM else s.drop_after_seconds_tron
    )
    return timedelta(seconds=secs)


async def verify(db: AsyncSession, tx: Transaction) -> Transaction:
    """Re-derive the transaction's status from the chain. Caller holds a row lock. Commits.

    Raises AppError(chain_unavailable / chain_call_failed) if the chain can't be read; the status is
    left unchanged in that case (never upgraded on missing data).
    """
    if tx.status in TERMINAL or tx.tx_hash is None:
        return tx
    network = tx.network
    adapter = get_adapter(network)
    now = now_utc()
    tx.last_checked_at = now
    try:
        obs = await adapter.observe_transaction(tx.tx_hash)
    except (ChainUnavailableError, ChainCallError) as exc:
        await db.commit()
        raise chain_error(network.key, exc) from None

    raw = dict(tx.raw_receipt or {})
    if obs.sender:
        raw["sender"] = obs.sender
    if obs.nonce is not None:
        tx.sender_nonce = obs.nonce
    if obs.found and tx.first_seen_at is None:
        tx.first_seen_at = now
    was_mined = tx.block_hash is not None

    if not obs.mined:
        tx.raw_receipt = raw
        if was_mined:
            await _remove_events(db, tx, now)
            tx.block_number = tx.block_hash = tx.block_timestamp = None
            tx.confirmations = 0
            _transition(
                db,
                tx,
                TxStatus.PENDING,
                "reorg: transaction is no longer in the canonical chain",
                obs,
            )
        elif obs.found:
            _transition(db, tx, TxStatus.PENDING, "broadcast; waiting for block inclusion", obs)
        else:
            sender = raw.get("sender")
            started = tx.first_seen_at or tx.submitted_at or tx.created_at
            if (
                tx.sender_nonce is not None
                and sender
                and await adapter.nonce_used(sender, tx.sender_nonce)
            ):
                _transition(
                    db,
                    tx,
                    TxStatus.REPLACED,
                    f"nonce {tx.sender_nonce} was used by another transaction",
                    obs,
                )
            elif now - started > _drop_after(network):
                _transition(
                    db,
                    tx,
                    TxStatus.DROPPED,
                    f"not seen on chain within {_drop_after(network)}",
                    obs,
                )
            else:
                _transition(db, tx, TxStatus.PENDING, "not yet seen by the network", obs)
        await db.commit()
        return tx

    assert obs.block is not None
    if not obs.canonical:
        _transition(db, tx, TxStatus.PENDING, "its block is being reorganised; waiting", obs)
        await db.commit()
        return tx

    if was_mined and tx.block_hash != obs.block.hash:
        await _remove_events(db, tx, now)
        log.warning(
            "reorg: %s %s moved from %s to %s",
            network.key,
            tx.tx_hash,
            tx.block_hash,
            obs.block.hash,
        )

    tx.block_number = obs.block.number
    tx.block_hash = obs.block.hash
    tx.block_timestamp = obs.block.time
    tx.confirmations = obs.confirmations
    tx.raw_receipt = {**raw, **obs.raw, "provider": obs.provider}

    def fail(reason: str) -> Transaction:
        tx.failure_reason = reason
        if tx.from_address is None:
            tx.from_address = obs.sender
        _transition(db, tx, TxStatus.FAILED, reason, obs)
        tx.finalized_at = now if obs.final else None  # the failure itself is final
        return tx

    if not obs.success:
        fail(obs.failure_reason or "execution failed")
        await db.commit()
        return tx

    tokens = await approved_token_map(db, network)
    if tx.token is not None:  # a token disabled later must not flip an already-matched transfer
        tokens.setdefault(tx.token.contract_address, tx.token)
    approved = [t for t in obs.transfers if t.contract in tokens]
    if not approved:
        fail("transaction succeeded but contains no transfer of an approved token")
        await db.commit()
        return tx

    await _upsert_events(db, tx, approved, tokens, obs)
    wallet_addr = await wallet_address_on(db, tx.submitted_wallet_id, tx.network_id)
    watched = set() if wallet_addr else await watched_addresses(db, tx.network_id)
    primary, why = _select_primary(tx, approved, wallet_addr, watched)
    if primary is None:
        fail(why)
        await db.commit()
        return tx

    tx.token = tokens[primary.contract]
    tx.from_address = primary.from_address
    tx.to_address = primary.to_address
    tx.amount_raw = _summary_amount(tx, primary, approved)
    tx.failure_reason = None
    if obs.final:
        tx.finalized_at = now
        _transition(db, tx, TxStatus.FINALIZED, "finality policy met", obs)
    else:
        _transition(
            db,
            tx,
            TxStatus.CONFIRMED,
            f"in block {obs.block.number}; {obs.confirmations} confirmation(s), awaiting finality",
            obs,
        )
    await db.commit()
    return tx


async def lock_transaction(
    db: AsyncSession, tx_id: uuid.UUID, skip_locked: bool = False
) -> Transaction | None:
    q = (
        select(Transaction)
        .where(Transaction.id == tx_id)
        .with_for_update(of=Transaction, skip_locked=skip_locked)
    )
    return await db.scalar(q)
