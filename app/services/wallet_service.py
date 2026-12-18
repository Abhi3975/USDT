"""Wallet registration and ownership proof via one-time signed challenges.

The backend only ever sees public addresses and signatures. It never receives, stores or derives
private keys or recovery phrases.
"""

import secrets
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.chains.addresses import InvalidAddressError, normalize_address
from app.chains.signatures import InvalidSignatureError, recover_signer
from app.core.config import get_settings
from app.core.errors import AppError, not_found
from app.core.security import utcnow
from app.models import BlockchainNetwork, Wallet, WalletAddress, WalletChallenge
from app.models.enums import AddressVerification, ChainFamily, WalletStatus
from app.schemas.wallet import ConnectRequest, VerifyOwnershipRequest, WalletCreate
from app.services import audit
from app.services.audit import RequestContext
from app.services.network_service import get_network

SIGNING_METHODS = {
    ChainFamily.EVM: "eip191_personal_sign",
    ChainFamily.TRON: "tron_sign_message_v2",
}


def _normalize(network: BlockchainNetwork, address: str) -> str:
    try:
        return normalize_address(network.family, address)
    except InvalidAddressError as exc:
        raise AppError(
            "invalid_address",
            f"Invalid {network.name} address: {exc}",
            422,
            details={"network": network.key},
        ) from None


async def _user_has_active_address(
    db: AsyncSession,
    user_id: uuid.UUID,
    network_id: uuid.UUID,
    address: str,
    exclude_wallet_id: uuid.UUID | None = None,
) -> bool:
    q = (
        select(WalletAddress.id)
        .join(Wallet)
        .where(
            Wallet.user_id == user_id,
            Wallet.status == WalletStatus.ACTIVE,
            WalletAddress.network_id == network_id,
            WalletAddress.address == address,
        )
    )
    if exclude_wallet_id is not None:
        q = q.where(Wallet.id != exclude_wallet_id)
    return (await db.scalar(q.limit(1))) is not None


async def get_user_wallet(
    db: AsyncSession, user_id: uuid.UUID, wallet_id: uuid.UUID, lock: bool = False
) -> Wallet:
    q = select(Wallet).where(Wallet.id == wallet_id, Wallet.user_id == user_id)
    if lock:
        q = q.with_for_update()
    wallet = await db.scalar(q)
    if wallet is None:  # also covers other users' wallets: never reveal that they exist
        raise not_found("Wallet")
    return wallet


async def create_wallet(
    db: AsyncSession, user_id: uuid.UUID, data: WalletCreate, ctx: RequestContext
) -> Wallet:
    wallet = Wallet(
        user_id=user_id, wallet_type=data.wallet_type, label=data.label, provider=data.provider
    )
    seen: set[uuid.UUID] = set()
    for item in data.addresses:
        network = await get_network(db, item.network)
        if network.id in seen:
            raise AppError(
                "duplicate_network", f"Only one address per network ({network.key})", 422
            )
        seen.add(network.id)
        address = _normalize(network, item.address)
        if await _user_has_active_address(db, user_id, network.id, address):
            raise AppError(
                "address_already_registered",
                f"{address} is already registered on {network.key} in one of your wallets",
                409,
            )
        wallet.addresses.append(
            WalletAddress(network_id=network.id, address=address, network=network)
        )
    db.add(wallet)
    await db.flush()
    audit.record(
        db,
        "wallet.registered",
        ctx,
        actor_user_id=user_id,
        target_type="wallet",
        target_id=wallet.id,
        addresses=[{"network": a.network.key, "address": a.address} for a in wallet.addresses],
    )
    await db.commit()
    return wallet


def build_challenge_message(
    network: BlockchainNetwork,
    address: str,
    nonce: str,
    challenge_id: uuid.UUID,
    issued_at: str,
    expires_at: str,
) -> str:
    s = get_settings()
    return (
        f"{s.app_domain} wants you to prove you own this wallet address.\n"
        "\n"
        "Signing this message links the address to your account. It does not authorise any "
        "transaction and cannot move funds.\n"
        "\n"
        f"Network: {network.name} ({network.key})\n"
        f"Address: {address}\n"
        f"URI: {s.app_uri}\n"
        f"Nonce: {nonce}\n"
        f"Challenge ID: {challenge_id}\n"
        f"Issued At: {issued_at}\n"
        f"Expiration Time: {expires_at}"
    )


async def start_challenge(
    db: AsyncSession, user_id: uuid.UUID, data: ConnectRequest, ctx: RequestContext
) -> WalletChallenge:
    network = await get_network(db, data.network)
    address = _normalize(network, data.address)

    if data.wallet_id is not None:
        wallet = await get_user_wallet(db, user_id, data.wallet_id)
        if wallet.status != WalletStatus.ACTIVE:
            raise AppError("wallet_disconnected", "This wallet has been disconnected", 409)
        existing = next((a for a in wallet.addresses if a.network_id == network.id), None)
        if existing is not None and existing.address != address:
            raise AppError(
                "network_address_mismatch",
                f"This wallet already has a different {network.key} address",
                409,
            )
    if await _user_has_active_address(
        db, user_id, network.id, address, exclude_wallet_id=data.wallet_id
    ):
        raise AppError(
            "address_already_registered",
            f"{address} is already registered on {network.key} in another of your wallets",
            409,
        )

    now = utcnow().replace(microsecond=0)
    expires = now + timedelta(seconds=get_settings().wallet_challenge_ttl_seconds)
    challenge_id = uuid.uuid4()
    nonce = secrets.token_hex(16)
    challenge = WalletChallenge(
        id=challenge_id,
        user_id=user_id,
        wallet_id=data.wallet_id,
        network_id=network.id,
        network=network,
        address=address,
        wallet_type=data.wallet_type,
        label=data.label,
        provider=data.provider,
        nonce=nonce,
        message=build_challenge_message(
            network,
            address,
            nonce,
            challenge_id,
            now.isoformat().replace("+00:00", "Z"),
            expires.isoformat().replace("+00:00", "Z"),
        ),
        expires_at=expires,
    )
    db.add(challenge)
    audit.record(
        db,
        "wallet.challenge.created",
        ctx,
        actor_user_id=user_id,
        target_type="wallet_challenge",
        target_id=challenge_id,
        network=network.key,
        address=address,
    )
    await db.commit()
    return challenge


async def verify_ownership(
    db: AsyncSession, user_id: uuid.UUID, data: VerifyOwnershipRequest, ctx: RequestContext
) -> Wallet:
    s = get_settings()
    challenge = await db.scalar(
        select(WalletChallenge)
        .where(WalletChallenge.id == data.challenge_id, WalletChallenge.user_id == user_id)
        .with_for_update(of=WalletChallenge)
    )
    if challenge is None:
        raise not_found("Challenge")
    if challenge.used_at is not None:
        raise AppError("challenge_used", "This challenge was already used, request a new one", 409)
    if challenge.expires_at <= utcnow():
        raise AppError("challenge_expired", "This challenge has expired, request a new one", 410)
    if challenge.attempts >= s.wallet_challenge_max_attempts:
        raise AppError("challenge_locked", "Too many failed attempts, request a new challenge", 429)

    challenge.attempts += 1
    network = challenge.network
    try:
        signer = recover_signer(network.family, challenge.message, data.signature)
    except InvalidSignatureError:
        signer = None
    if signer != challenge.address:
        audit.record(
            db,
            "wallet.ownership.failed",
            ctx,
            actor_user_id=user_id,
            target_type="wallet_challenge",
            target_id=challenge.id,
            network=network.key,
            address=challenge.address,
            attempts=challenge.attempts,
        )
        await db.commit()
        raise AppError(
            "signature_invalid",
            "The signature does not match this address and challenge",
            400,
            details={"attempts_left": max(0, s.wallet_challenge_max_attempts - challenge.attempts)},
        )

    challenge.used_at = utcnow()
    if challenge.wallet_id is not None:
        wallet = await get_user_wallet(db, user_id, challenge.wallet_id, lock=True)
        if wallet.status != WalletStatus.ACTIVE:
            raise AppError("wallet_disconnected", "This wallet has been disconnected", 409)
    else:
        wallet = Wallet(
            user_id=user_id,
            wallet_type=challenge.wallet_type,
            label=challenge.label,
            provider=challenge.provider,
            addresses=[],
        )
        db.add(wallet)
        await db.flush()

    addr = next((a for a in wallet.addresses if a.network_id == network.id), None)
    if addr is None:
        addr = WalletAddress(network_id=network.id, address=challenge.address, network=network)
        wallet.addresses.append(addr)
    elif addr.address != challenge.address:
        raise AppError(
            "network_address_mismatch", "Wallet address changed during verification", 409
        )
    addr.verification_status = AddressVerification.VERIFIED
    addr.verification_method = SIGNING_METHODS[network.family]
    addr.verified_at = utcnow()

    audit.record(
        db,
        "wallet.ownership.verified",
        ctx,
        actor_user_id=user_id,
        target_type="wallet",
        target_id=wallet.id,
        network=network.key,
        address=challenge.address,
        method=addr.verification_method,
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise AppError("conflict", "The wallet changed at the same time, try again", 409) from None
    await db.refresh(wallet)
    return wallet


async def list_wallets(
    db: AsyncSession, user_id: uuid.UUID, include_disconnected: bool = False
) -> list[Wallet]:
    q = select(Wallet).where(Wallet.user_id == user_id).order_by(Wallet.created_at)
    if not include_disconnected:
        q = q.where(Wallet.status == WalletStatus.ACTIVE)
    return list(await db.scalars(q))


async def disconnect_wallet(
    db: AsyncSession, user_id: uuid.UUID, wallet_id: uuid.UUID, ctx: RequestContext
) -> None:
    """Soft delete: history stays linked, but the wallet no longer counts as the user's."""
    wallet = await get_user_wallet(db, user_id, wallet_id, lock=True)
    if wallet.status == WalletStatus.DISCONNECTED:
        return
    wallet.status = WalletStatus.DISCONNECTED
    wallet.disconnected_at = utcnow()
    audit.record(
        db,
        "wallet.disconnected",
        ctx,
        actor_user_id=user_id,
        target_type="wallet",
        target_id=wallet.id,
    )
    await db.commit()
