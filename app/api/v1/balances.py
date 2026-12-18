import uuid
from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import DB, Auth
from app.chains.addresses import InvalidAddressError, normalize_address
from app.chains.types import Commitment
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.rate_limit import enforce
from app.models.enums import WalletStatus
from app.schemas.balance import AddressBalancesOut, BalanceOut, WalletBalancesOut
from app.services import balance_service, wallet_service
from app.services.network_service import get_network

router = APIRouter(tags=["balances"])

CommitmentQ = Annotated[
    Commitment,
    Query(description="latest = newest block; final = finalized (Ethereum) / solidified (TRON)"),
]
RefreshQ = Annotated[bool, Query(description="Skip the short cache and read the chain now")]


@router.get("/balances/{network}/{address}", response_model=list[BalanceOut])
async def address_balance(
    network: str,
    address: str,
    current: Auth,
    db: DB,
    token: Annotated[
        str | None, Query(description="Approved token contract; all if omitted")
    ] = None,
    commitment: CommitmentQ = "latest",
    refresh: RefreshQ = False,
):
    """Read any public address's approved-token balances straight from the chain."""
    await enforce(f"balance:user:{current.id}", get_settings().rate_limit_balance_per_window)
    net = await get_network(db, network)
    try:
        normalized = normalize_address(net.family, address)
    except InvalidAddressError as exc:
        raise AppError("invalid_address", f"Invalid {net.name} address: {exc}", 422) from None
    return await balance_service.address_balances(db, net, normalized, commitment, refresh, token)


@router.get("/wallets/{wallet_id}/balances", response_model=WalletBalancesOut)
async def wallet_balances(
    wallet_id: uuid.UUID,
    current: Auth,
    db: DB,
    commitment: CommitmentQ = "latest",
    refresh: RefreshQ = False,
):
    """Balances of every address in one of your wallets. A network that can't be reached reports
    an error for that address only; it never returns a made-up number."""
    await enforce(f"balance:user:{current.id}", get_settings().rate_limit_balance_per_window)
    wallet = await wallet_service.get_user_wallet(db, current.id, wallet_id)
    if wallet.status != WalletStatus.ACTIVE:
        raise AppError("wallet_disconnected", "This wallet has been disconnected", 409)
    out = []
    for addr in wallet.addresses:
        item = AddressBalancesOut(
            network=addr.network.key,
            address=addr.address,
            verification_status=addr.verification_status.value,
            balances=[],
        )
        if not addr.network.enabled:
            item.error = {"code": "unsupported_network", "message": "Network is not enabled"}
        else:
            try:
                item.balances = await balance_service.address_balances(
                    db, addr.network, addr.address, commitment, refresh
                )
            except AppError as exc:
                item.error = {"code": exc.code, "message": exc.message}
        out.append(item)
    return WalletBalancesOut(wallet_id=str(wallet.id), addresses=out)
