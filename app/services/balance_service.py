"""On-chain token balances. Never reads a balance from the database and never fabricates one."""

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.chains.abi import format_units
from app.chains.addresses import InvalidAddressError, normalize_address
from app.chains.registry import get_adapter
from app.chains.rpc import ChainCallError, ChainUnavailableError
from app.chains.types import Commitment
from app.core.cache import get_cache
from app.core.config import get_settings
from app.core.errors import AppError
from app.models import BlockchainNetwork, TokenRegistry
from app.schemas.balance import BalanceOut

log = logging.getLogger(__name__)


def chain_error(network: str, exc: Exception) -> AppError:
    if isinstance(exc, ChainUnavailableError):
        return AppError(
            "chain_unavailable",
            f"Could not reach any {network} RPC provider. No balance is shown rather than a guess.",
            503,
            details={"network": network},
        )
    return AppError("chain_call_failed", f"{network}: {exc}", 502, details={"network": network})


async def approved_tokens(
    db: AsyncSession, network: BlockchainNetwork, contract: str | None = None
) -> list[TokenRegistry]:
    q = select(TokenRegistry).where(
        TokenRegistry.network_id == network.id, TokenRegistry.enabled.is_(True)
    )
    tokens = list(await db.scalars(q))
    if contract is None:
        return tokens
    try:
        wanted = normalize_address(network.family, contract)
    except InvalidAddressError as exc:
        raise AppError("invalid_address", f"Invalid token contract: {exc}", 422) from None
    match = [t for t in tokens if t.contract_address == wanted]
    if not match:
        # Unknown or unapproved contracts are rejected outright, whatever their name or symbol.
        raise AppError(
            "token_not_approved",
            f"{wanted} is not an approved token on {network.key}",
            422,
            details={"network": network.key, "contract": wanted},
        )
    return match


async def read_balance(
    network: BlockchainNetwork,
    token: TokenRegistry,
    address: str,
    commitment: Commitment,
    refresh: bool,
) -> BalanceOut:
    s = get_settings()
    cache_key = f"bal:{network.key}:{token.contract_address}:{address}:{commitment}"
    cache = get_cache()
    if not refresh and s.balance_cache_ttl_seconds:
        hit = await cache.get(cache_key)
        if hit is not None:
            return BalanceOut(**{**hit, "cached": True})

    try:
        read = await get_adapter(network).token_balance(token.contract_address, address, commitment)
    except (ChainUnavailableError, ChainCallError) as exc:
        raise chain_error(network.key, exc) from None

    if read.decimals != token.decimals:
        # The registry and the contract disagree: showing either number could be wrong by orders
        # of magnitude, so refuse and alert.
        log.critical(
            "Decimals mismatch for %s %s: registry %s, chain %s",
            network.key,
            token.contract_address,
            token.decimals,
            read.decimals,
        )
        raise AppError(
            "token_misconfigured",
            "Token decimals on-chain do not match the registry; balance withheld",
            502,
            details={"network": network.key, "contract": token.contract_address},
        )

    out = BalanceOut(
        network=network.key,
        chain_id=network.chain_id,
        token_symbol=token.symbol,
        token_name=token.name,
        token_contract=token.contract_address,
        token_classification=token.classification,
        token_issuer=token.issuer,
        wallet_address=address,
        balance_raw=str(read.raw),
        decimals=read.decimals,
        balance=format_units(read.raw, read.decimals),
        block_number=read.block.number,
        block_hash=read.block.hash,
        block_time=read.block.time,
        commitment=commitment,
        provider=read.provider,
        fetched_at=datetime.now(UTC),
        cached=False,
    )
    if s.balance_cache_ttl_seconds:
        await cache.set(cache_key, out.model_dump(mode="json"), s.balance_cache_ttl_seconds)
    return out


async def address_balances(
    db: AsyncSession,
    network: BlockchainNetwork,
    address: str,
    commitment: Commitment,
    refresh: bool,
    contract: str | None = None,
) -> list[BalanceOut]:
    tokens = await approved_tokens(db, network, contract)
    return [await read_balance(network, t, address, commitment, refresh) for t in tokens]
