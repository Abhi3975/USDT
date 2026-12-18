from fastapi import APIRouter

from app.api.deps import DB
from app.models import TokenRegistry
from app.schemas.chain import NetworkOut, TokenOut
from app.services import network_service

router = APIRouter(tags=["registry"])


def token_out(t: TokenRegistry) -> TokenOut:
    return TokenOut(
        id=t.id,
        network=t.network.key,
        contract_address=t.contract_address,
        symbol=t.symbol,
        name=t.name,
        decimals=t.decimals,
        classification=t.classification,
        issuer=t.issuer,
        verification_source=t.verification_source,
        verified_at=t.verified_at,
        enabled=t.enabled,
        notes=t.notes,
    )


@router.get("/networks", response_model=list[NetworkOut])
async def list_networks(db: DB):
    """Enabled networks and their finality policy."""
    return await network_service.list_networks(db)


@router.get("/tokens", response_model=list[TokenOut])
async def list_tokens(db: DB, network: str | None = None):
    """Approved (verified and enabled) tokens, with their issuer classification."""
    return [token_out(t) for t in await network_service.list_tokens(db, network)]
