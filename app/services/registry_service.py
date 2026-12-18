"""Authorised, audited changes to the token registry. Every step re-reads the contract on-chain."""

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.chains.addresses import InvalidAddressError, normalize_address
from app.chains.registry import get_adapter
from app.chains.rpc import ChainCallError, ChainUnavailableError
from app.chains.types import TokenMetadata
from app.core.errors import AppError, not_found
from app.core.security import utcnow
from app.models import BlockchainNetwork, TokenRegistry
from app.models.enums import TokenClassification
from app.schemas.chain import TokenCreate, TokenVerify
from app.services import audit
from app.services.audit import RequestContext
from app.services.balance_service import chain_error
from app.services.network_service import get_network


async def _metadata(network: BlockchainNetwork, contract: str) -> TokenMetadata:
    try:
        return await get_adapter(network).token_metadata(contract)
    except ChainCallError as exc:
        raise AppError(
            "not_a_token", f"{contract} on {network.key} is not a readable token: {exc}", 422
        ) from None
    except ChainUnavailableError as exc:
        raise chain_error(network.key, exc) from None


def _check_classification(network: BlockchainNetwork, classification: TokenClassification) -> None:
    if network.is_testnet and classification != TokenClassification.TEST_TOKEN:
        raise AppError(
            "invalid_classification", "Testnet tokens must be classified as test_token", 422
        )
    if not network.is_testnet and classification == TokenClassification.TEST_TOKEN:
        raise AppError("invalid_classification", "test_token is only for testnets", 422)


async def get_token(db: AsyncSession, token_id: uuid.UUID, lock: bool = False) -> TokenRegistry:
    q = select(TokenRegistry).where(TokenRegistry.id == token_id)
    if lock:
        q = q.with_for_update(of=TokenRegistry)
    token = await db.scalar(q)
    if token is None:
        raise not_found("Token")
    return token


async def add_token(
    db: AsyncSession, admin_id: uuid.UUID, data: TokenCreate, ctx: RequestContext
) -> TokenRegistry:
    network = await get_network(db, data.network, require_enabled=False)
    _check_classification(network, data.classification)
    try:
        contract = normalize_address(network.family, data.contract_address)
    except InvalidAddressError as exc:
        raise AppError("invalid_address", f"Invalid contract address: {exc}", 422) from None
    exists = await db.scalar(
        select(TokenRegistry.id).where(
            TokenRegistry.network_id == network.id, TokenRegistry.contract_address == contract
        )
    )
    if exists:
        raise AppError("token_exists", "This contract is already in the registry", 409)

    meta = await _metadata(network, contract)
    token = TokenRegistry(
        network_id=network.id,
        network=network,
        contract_address=contract,
        symbol=meta.symbol[:16],
        name=(data.name or meta.name)[:64],
        decimals=meta.decimals,
        classification=data.classification,
        issuer=data.issuer,
        notes=data.notes,
        enabled=False,
    )
    db.add(token)
    await db.flush()
    audit.record(
        db,
        "registry.token.added",
        ctx,
        actor_user_id=admin_id,
        target_type="token",
        target_id=token.id,
        network=network.key,
        contract=contract,
        classification=data.classification.value,
        issuer=data.issuer,
        onchain={"symbol": meta.symbol, "name": meta.name, "decimals": meta.decimals},
    )
    await db.commit()
    return token


async def verify_token(
    db: AsyncSession,
    admin_id: uuid.UUID,
    token_id: uuid.UUID,
    data: TokenVerify,
    ctx: RequestContext,
) -> TokenRegistry:
    token = await get_token(db, token_id, lock=True)
    meta = await _metadata(token.network, token.contract_address)
    if not (meta.decimals == token.decimals == data.expected_decimals):
        audit.record(
            db,
            "registry.token.verify_failed",
            ctx,
            actor_user_id=admin_id,
            target_type="token",
            target_id=token.id,
            registry_decimals=token.decimals,
            onchain_decimals=meta.decimals,
            expected_decimals=data.expected_decimals,
        )
        await db.commit()
        raise AppError(
            "decimals_mismatch",
            "Decimals differ between the issuer, the registry and the contract",
            422,
            details={
                "expected": data.expected_decimals,
                "registry": token.decimals,
                "onchain": meta.decimals,
            },
        )
    token.verified_at = utcnow()
    token.verified_by = admin_id
    token.verification_source = data.verification_source
    audit.record(
        db,
        "registry.token.verified",
        ctx,
        actor_user_id=admin_id,
        target_type="token",
        target_id=token.id,
        network=token.network.key,
        contract=token.contract_address,
        source=data.verification_source,
        onchain={"symbol": meta.symbol, "name": meta.name, "decimals": meta.decimals},
    )
    await db.commit()
    return token


async def set_enabled(
    db: AsyncSession, admin_id: uuid.UUID, token_id: uuid.UUID, enabled: bool, ctx: RequestContext
) -> TokenRegistry:
    token = await get_token(db, token_id, lock=True)
    if enabled and (token.verified_at is None or not token.verification_source):
        raise AppError(
            "token_not_verified", "Record a verification before enabling this token", 409
        )
    if token.enabled != enabled:
        token.enabled = enabled
        audit.record(
            db,
            "registry.token.enabled" if enabled else "registry.token.disabled",
            ctx,
            actor_user_id=admin_id,
            target_type="token",
            target_id=token.id,
            network=token.network.key,
            contract=token.contract_address,
        )
        await db.commit()
    return token
