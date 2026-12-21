"""Prepare (validate + unsigned payload), submit (record a client-broadcast hash), list and read."""

import uuid
from datetime import timedelta

from sqlalchemy import exists, func, or_, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.chains.abi import encode_transfer, format_units
from app.chains.addresses import (
    InvalidAddressError,
    normalize_address,
    tron_address_to_bytes20,
)
from app.chains.registry import get_adapter
from app.chains.rpc import ChainCallError, ChainUnavailableError
from app.core.config import get_settings
from app.core.errors import AppError, not_found
from app.models import (
    BlockchainNetwork,
    TokenRegistry,
    Transaction,
    TransactionEvent,
    TransactionStatusHistory,
    Wallet,
    WalletAddress,
)
from app.models.enums import AddressVerification, ChainFamily, TxStatus, WalletStatus
from app.schemas.transaction import (
    ChainLookupOut,
    EventOut,
    FeeOut,
    HistoryOut,
    PrepareOut,
    PrepareRequest,
    SubmitRequest,
    TokenRef,
    TransactionOut,
)
from app.services import audit, balance_service, verification_service
from app.services.audit import RequestContext
from app.services.balance_service import chain_error
from app.services.network_service import get_network
from app.services.verification_service import (
    _transition,
    normalize_tx_hash,
    now_utc,
    user_addresses,
)
from app.services.wallet_service import get_user_wallet


def parse_units(amount: str, decimals: int) -> int:
    whole, _, frac = amount.partition(".")
    if len(frac) > decimals:
        raise AppError(
            "too_many_decimals", f"This token has {decimals} decimals; got {len(frac)}", 422
        )
    raw = int(whole) * 10**decimals + int(frac.ljust(decimals, "0") or "0")
    if raw <= 0:
        raise AppError("invalid_amount", "Amount must be greater than zero", 422)
    if raw >= 2**256:
        raise AppError("invalid_amount", "Amount is too large", 422)
    return raw


async def _verified_sender(
    db: AsyncSession, user_id: uuid.UUID, wallet_id: uuid.UUID, network: BlockchainNetwork
) -> tuple[Wallet, WalletAddress]:
    wallet = await get_user_wallet(db, user_id, wallet_id)
    if wallet.status != WalletStatus.ACTIVE:
        raise AppError("wallet_disconnected", "This wallet has been disconnected", 409)
    addr = next((a for a in wallet.addresses if a.network_id == network.id), None)
    if addr is None:
        raise AppError("no_address_on_network", f"This wallet has no {network.key} address", 409)
    if addr.verification_status != AddressVerification.VERIFIED:
        raise AppError(
            "address_not_verified", "Prove ownership of this address before sending from it", 409
        )
    return wallet, addr


def _token_ref(token) -> TokenRef:
    return TokenRef(
        symbol=token.symbol,
        contract=token.contract_address,
        decimals=token.decimals,
        classification=token.classification,
        issuer=token.issuer,
    )


async def _by_idempotency_key(db: AsyncSession, user_id: uuid.UUID, key: str) -> Transaction | None:
    return await db.scalar(
        select(Transaction).where(
            Transaction.submitted_by_user_id == user_id, Transaction.idempotency_key == key
        )
    )


def _replay_prepare(earlier: Transaction, request_fp: dict) -> PrepareOut:
    payload = earlier.intent_payload or {}
    if payload.get("request") != request_fp:
        raise AppError(
            "idempotency_key_reused", "This Idempotency-Key was used for a different request", 422
        )
    return PrepareOut.model_validate(payload["response"])


async def prepare(
    db: AsyncSession,
    user_id: uuid.UUID,
    data: PrepareRequest,
    ctx: RequestContext,
    idempotency_key: str | None = None,
) -> PrepareOut:
    request_fp = data.model_dump(mode="json")
    if idempotency_key:
        earlier = await _by_idempotency_key(db, user_id, idempotency_key)
        if earlier is not None:
            return _replay_prepare(earlier, request_fp)
    network = await get_network(db, data.network)
    wallet, sender = await _verified_sender(db, user_id, data.wallet_id, network)
    [token] = await balance_service.approved_tokens(db, network, data.token_contract)
    try:
        recipient = normalize_address(network.family, data.to_address)
    except InvalidAddressError as exc:
        raise AppError("invalid_address", f"Invalid recipient: {exc}", 422) from None
    if recipient == sender.address:
        raise AppError("self_transfer", "Recipient is the sending address", 422)
    if recipient == token.contract_address:
        raise AppError("invalid_recipient", "Sending tokens to the token contract loses them", 422)
    amount = parse_units(data.amount, token.decimals)

    balance = await balance_service.read_balance(
        network, token, sender.address, "latest", refresh=True
    )
    if amount > int(balance.balance_raw):
        raise AppError(
            "insufficient_balance",
            f"On-chain balance is {balance.balance} {token.symbol}",
            422,
            details={
                "available": balance.balance,
                "requested": data.amount,
                "block": balance.block_number,
            },
        )
    try:
        fee = await get_adapter(network).estimate_transfer(
            token.contract_address, sender.address, recipient, amount
        )
    except ChainCallError as exc:
        raise AppError(
            "transfer_would_fail", f"The chain rejects this transfer: {exc}", 422
        ) from None
    except ChainUnavailableError as exc:
        raise chain_error(network.key, exc) from None

    warnings = []
    if not fee.sufficient:
        warnings.append(
            f"Not enough {network.native_symbol} for the network fee "
            f"(need about {format_units(fee.fee_raw, fee.native_decimals)})"
        )
    if network.family == ChainFamily.EVM:
        unsigned = {
            "type": "evm_contract_call",
            "chain_id": network.chain_id,
            "from": sender.address,
            "to": token.contract_address,
            "value": "0x0",
            "data": "0x" + encode_transfer(bytes.fromhex(recipient[2:]), amount),
            "gas_limit": hex(fee.details["gas_limit"]),
        }
    else:
        unsigned = {
            "type": "tron_trigger_smart_contract",
            "owner_address": sender.address,
            "contract_address": token.contract_address,
            "function_selector": "transfer(address,uint256)",
            "parameter": encode_transfer(tron_address_to_bytes20(recipient), amount)[8:],
            "call_value": 0,
            "fee_limit": fee.details["fee_limit_sun"],
        }

    expires = now_utc() + timedelta(seconds=get_settings().intent_ttl_seconds)
    tx = Transaction(
        id=uuid.uuid4(),
        network_id=network.id,
        network=network,
        token_id=token.id,
        token=token,
        tx_hash=None,
        status=TxStatus.CREATED,
        submitted_by_user_id=user_id,
        submitted_wallet_id=wallet.id,
        expected_from_address=sender.address,
        expected_to_address=recipient,
        expected_amount_raw=amount,
        intent_expires_at=expires,
        idempotency_key=idempotency_key,
    )
    db.add(tx)
    await db.flush()
    db.add(
        TransactionStatusHistory(
            transaction_id=tx.id,
            from_status=None,
            to_status=TxStatus.CREATED,
            reason="transfer prepared",
        )
    )
    audit.record(
        db,
        "transaction.prepared",
        ctx,
        actor_user_id=user_id,
        target_type="transaction",
        target_id=tx.id,
        network=network.key,
        token=token.contract_address,
        to=recipient,
        amount_raw=str(amount),
    )
    out = PrepareOut(
        intent_id=tx.id,
        expires_at=expires,
        network=network.key,
        chain_id=network.chain_id,
        token=_token_ref(token),
        from_address=sender.address,
        to_address=recipient,
        amount=format_units(amount, token.decimals),
        amount_raw=str(amount),
        token_balance=balance.balance,
        token_balance_block=balance.block_number,
        fee=FeeOut(
            symbol=network.native_symbol,
            fee_raw=str(fee.fee_raw),
            fee=format_units(fee.fee_raw, fee.native_decimals),
            native_balance=format_units(fee.native_balance_raw, fee.native_decimals),
            sufficient=fee.sufficient,
            details=fee.details,
        ),
        unsigned_transaction=unsigned,
        warnings=warnings,
    )
    tx.intent_payload = {"request": request_fp, "response": out.model_dump(mode="json")}
    try:
        await db.commit()
    except IntegrityError:  # the same key raced in on a parallel request
        await db.rollback()
        earlier = await _by_idempotency_key(db, user_id, idempotency_key or "")
        if earlier is None:
            raise
        return _replay_prepare(earlier, request_fp)
    return out


async def submit(
    db: AsyncSession, user_id: uuid.UUID, data: SubmitRequest, ctx: RequestContext
) -> tuple[Transaction, bool]:
    """Record a hash the client broadcast. Returns (transaction, verification_deferred)."""
    network = await get_network(db, data.network)
    tx_hash = normalize_tx_hash(network.family, data.transaction_hash)
    wallet, _ = await _verified_sender(db, user_id, data.wallet_id, network)
    now = now_utc()

    existing = await db.scalar(
        select(Transaction).where(
            Transaction.network_id == network.id, Transaction.tx_hash == tx_hash
        )
    )
    if data.intent_id is not None:
        intent = await db.scalar(
            select(Transaction)
            .where(Transaction.id == data.intent_id)
            .with_for_update(of=Transaction)
        )
        if intent is None or intent.submitted_by_user_id != user_id:
            raise not_found("Prepared transfer")
        if existing is not None and existing.id != intent.id:
            raise AppError("hash_already_submitted", "This hash is already recorded", 409)
        if intent.status != TxStatus.CREATED:
            if intent.tx_hash == tx_hash:
                return intent, False  # same submission repeated
            raise AppError("intent_used", "This prepared transfer was already submitted", 409)
        if intent.network_id != network.id or intent.submitted_wallet_id != wallet.id:
            raise AppError(
                "intent_mismatch", "Network or wallet differs from the prepared transfer", 409
            )
        if intent.intent_expires_at and intent.intent_expires_at < now:
            raise AppError(
                "intent_expired", "This prepared transfer expired; prepare it again", 410
            )
        intent.tx_hash = tx_hash
        intent.submitted_at = now
        _transition(db, intent, TxStatus.PENDING, "hash submitted by client")
        tx = intent
    elif existing is not None:
        if existing.submitted_by_user_id is None:  # first seen by an indexer; now claimed
            existing.submitted_by_user_id = user_id
            existing.submitted_wallet_id = wallet.id
            existing.submitted_at = now
        tx = existing
    else:
        tx = Transaction(
            id=uuid.uuid4(),
            network_id=network.id,
            network=network,
            tx_hash=tx_hash,
            status=TxStatus.PENDING,
            submitted_by_user_id=user_id,
            submitted_wallet_id=wallet.id,
            submitted_at=now,
        )
        db.add(tx)
        await db.flush()
        db.add(
            TransactionStatusHistory(
                transaction_id=tx.id,
                from_status=None,
                to_status=TxStatus.PENDING,
                reason="hash submitted by client",
            )
        )
    audit.record(
        db,
        "transaction.submitted",
        ctx,
        actor_user_id=user_id,
        target_type="transaction",
        target_id=tx.id,
        network=network.key,
        tx_hash=tx_hash,
    )
    try:
        await db.commit()
    except IntegrityError:  # a concurrent submit of the same hash won the race
        await db.rollback()
        tx = await db.scalar(
            select(Transaction).where(
                Transaction.network_id == network.id, Transaction.tx_hash == tx_hash
            )
        )
        assert tx is not None
        return tx, False

    locked = await verification_service.lock_transaction(db, tx.id)
    assert locked is not None
    deferred = False
    try:
        tx = await verification_service.verify(db, locked)
    except AppError as exc:
        if exc.code not in ("chain_unavailable", "chain_call_failed"):
            raise
        tx, deferred = locked, True  # recorded as PENDING; the worker retries
    if tx.submitted_by_user_id != user_id and (
        await find_visible_by_hash(db, user_id, network, tx_hash) is None
    ):
        # Someone else's record, and none of this user's addresses take part in it.
        raise AppError(
            "hash_already_submitted", "This hash is already recorded by another user", 409
        )
    return tx, deferred


def _visible_clause(user_id: uuid.UUID):
    mine = (
        select(WalletAddress.network_id, WalletAddress.address)
        .join(Wallet)
        .where(
            Wallet.user_id == user_id,
            Wallet.status == WalletStatus.ACTIVE,
            WalletAddress.verification_status == AddressVerification.VERIFIED,
        )
    )
    touches_me = exists().where(
        TransactionEvent.transaction_id == Transaction.id,
        or_(
            tuple_(TransactionEvent.network_id, TransactionEvent.from_address).in_(mine),
            tuple_(TransactionEvent.network_id, TransactionEvent.to_address).in_(mine),
        ),
    )
    return or_(Transaction.submitted_by_user_id == user_id, touches_me)


async def get_visible(db: AsyncSession, user_id: uuid.UUID, tx_id: uuid.UUID) -> Transaction:
    tx = await db.scalar(
        select(Transaction).where(Transaction.id == tx_id, _visible_clause(user_id))
    )
    if tx is None:
        raise not_found("Transaction")
    return tx


async def find_visible_by_hash(
    db: AsyncSession, user_id: uuid.UUID, network: BlockchainNetwork, tx_hash: str
) -> Transaction | None:
    return await db.scalar(
        select(Transaction).where(
            Transaction.network_id == network.id,
            Transaction.tx_hash == tx_hash,
            _visible_clause(user_id),
        )
    )


async def list_visible(
    db: AsyncSession,
    user_id: uuid.UUID,
    limit: int,
    offset: int,
    network: BlockchainNetwork | None = None,
    status: TxStatus | None = None,
) -> tuple[list[Transaction], int]:
    q = select(Transaction).where(_visible_clause(user_id))
    if network is not None:
        q = q.where(Transaction.network_id == network.id)
    if status is not None:
        q = q.where(Transaction.status == status)
    total = await db.scalar(select(func.count()).select_from(q.subquery())) or 0
    rows = await db.scalars(q.order_by(Transaction.created_at.desc()).limit(limit).offset(offset))
    return list(rows), total


async def to_out(
    db: AsyncSession,
    user_id: uuid.UUID,
    tx: Transaction,
    detail: bool = False,
    deferred: bool = False,
    mine_cache: dict | None = None,
) -> TransactionOut:
    network = tx.network
    if mine_cache is not None and network.id in mine_cache:
        mine = mine_cache[network.id]
    else:
        mine = await user_addresses(db, user_id, network.id)
        if mine_cache is not None:
            mine_cache[network.id] = mine
    # Same rule as the history direction filter: chain-derived parties, else the prepared intent.
    sender = tx.from_address or tx.expected_from_address
    recipient = tx.to_address or tx.expected_to_address
    direction = None
    if sender or recipient:
        out_, in_ = sender in mine, recipient in mine
        direction = (
            "self" if out_ and in_ else "outgoing" if out_ else "incoming" if in_ else "other"
        )
    decimals = tx.token.decimals if tx.token else None
    explorer = None
    if tx.tx_hash and network.explorer_url:
        path = "#/transaction" if network.family == ChainFamily.TRON else "tx"
        explorer = f"{network.explorer_url}/{path}/{tx.tx_hash}"
    out = TransactionOut(
        id=tx.id,
        network=network.key,
        tx_hash=tx.tx_hash,
        status=tx.status,
        direction=direction,
        token=_token_ref(tx.token) if tx.token else None,
        from_address=tx.from_address,
        to_address=tx.to_address,
        amount_raw=str(int(tx.amount_raw)) if tx.amount_raw is not None else None,
        amount=format_units(int(tx.amount_raw), decimals)
        if tx.amount_raw is not None and decimals is not None
        else None,
        block_number=tx.block_number,
        block_hash=tx.block_hash,
        block_time=tx.block_timestamp,
        confirmations=tx.confirmations,
        finality=f"{network.finality_mode.value}, {network.confirmations_required} blocks",
        finality_mode=network.finality_mode.value,
        confirmations_required=network.confirmations_required,
        is_final=tx.finalized_at is not None and tx.status in (TxStatus.FINALIZED, TxStatus.FAILED),
        failure_reason=tx.failure_reason,
        explorer_url=explorer,
        expected={
            "from": tx.expected_from_address,
            "to": tx.expected_to_address,
            "amount_raw": str(int(tx.expected_amount_raw)),
            "expires_at": tx.intent_expires_at.isoformat() if tx.intent_expires_at else None,
        }
        if tx.expected_amount_raw is not None
        else None,
        submitted_at=tx.submitted_at,
        last_checked_at=tx.last_checked_at,
        finalized_at=tx.finalized_at,
        created_at=tx.created_at,
        verification_deferred=deferred,
    )
    if detail:
        # Each event is formatted with its own token's decimals: a failed transaction has no
        # summary token, and one transaction may move more than one approved token.
        rows = await db.execute(
            select(TransactionEvent, TokenRegistry.decimals)
            .join(TokenRegistry, TokenRegistry.id == TransactionEvent.token_id)
            .where(TransactionEvent.transaction_id == tx.id)
            .order_by(TransactionEvent.log_index)
        )
        out.events = [
            EventOut(
                log_index=e.log_index,
                contract=e.contract_address,
                from_address=e.from_address,
                to_address=e.to_address,
                amount_raw=str(int(e.amount_raw)),
                amount=format_units(int(e.amount_raw), event_decimals),
                block_number=e.block_number,
                removed=e.removed_at is not None,
            )
            for e, event_decimals in rows.all()
        ]
        hist = await db.scalars(
            select(TransactionStatusHistory)
            .where(TransactionStatusHistory.transaction_id == tx.id)
            .order_by(TransactionStatusHistory.created_at, TransactionStatusHistory.id)
        )
        out.history = [
            HistoryOut(
                from_status=h.from_status,
                to_status=h.to_status,
                reason=h.reason,
                block_number=h.block_number,
                confirmations=h.confirmations,
                at=h.created_at,
            )
            for h in hist
        ]
    return out


async def live_lookup(db: AsyncSession, network: BlockchainNetwork, tx_hash: str) -> ChainLookupOut:
    try:
        obs = await get_adapter(network).observe_transaction(tx_hash)
    except (ChainUnavailableError, ChainCallError) as exc:
        raise chain_error(network.key, exc) from None
    tokens = await verification_service.approved_token_map(db, network)
    approved = [t for t in obs.transfers if t.contract in tokens]
    return ChainLookupOut(
        network=network.key,
        tx_hash=tx_hash,
        found=obs.found,
        mined=obs.mined,
        success=obs.success,
        failure_reason=obs.failure_reason,
        block_number=obs.block.number if obs.block else None,
        confirmations=obs.confirmations,
        final=obs.final,
        approved_transfers=[
            EventOut(
                log_index=t.log_index,
                contract=t.contract,
                from_address=t.from_address,
                to_address=t.to_address,
                amount_raw=str(t.amount),
                amount=format_units(t.amount, tokens[t.contract].decimals),
                block_number=obs.block.number if obs.block else 0,
                removed=False,
            )
            for t in approved
        ],
        other_transfer_events=len(obs.transfers) - len(approved),
    )
