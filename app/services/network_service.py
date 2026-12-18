from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models import BlockchainNetwork, TokenRegistry


async def get_network(
    db: AsyncSession, key: str, require_enabled: bool = True
) -> BlockchainNetwork:
    network = await db.scalar(select(BlockchainNetwork).where(BlockchainNetwork.key == key))
    if network is None or (require_enabled and not network.enabled):
        raise AppError(
            "unsupported_network", f"Network '{key}' is not supported or not enabled", 422
        )
    return network


async def list_networks(
    db: AsyncSession, include_disabled: bool = False
) -> list[BlockchainNetwork]:
    q = select(BlockchainNetwork).order_by(BlockchainNetwork.is_testnet, BlockchainNetwork.key)
    if not include_disabled:
        q = q.where(BlockchainNetwork.enabled.is_(True))
    return list(await db.scalars(q))


async def list_tokens(
    db: AsyncSession, network_key: str | None = None, include_disabled: bool = False
) -> list[TokenRegistry]:
    q = select(TokenRegistry).join(TokenRegistry.network).order_by(BlockchainNetwork.key)
    if network_key:
        q = q.where(BlockchainNetwork.key == network_key)
    if not include_disabled:
        q = q.where(TokenRegistry.enabled.is_(True), BlockchainNetwork.enabled.is_(True))
    return list(await db.scalars(q))
