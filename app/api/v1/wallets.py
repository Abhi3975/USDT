import uuid

from fastapi import APIRouter, Request, status

from app.api.deps import DB, Auth, Ctx
from app.core.config import get_settings
from app.core.rate_limit import enforce
from app.models import Wallet, WalletChallenge
from app.schemas.wallet import (
    ChallengeOut,
    ConnectRequest,
    VerifyOwnershipRequest,
    WalletAddressOut,
    WalletCreate,
    WalletOut,
)
from app.services import wallet_service

router = APIRouter(prefix="/wallets", tags=["wallets"])


def wallet_out(wallet: Wallet) -> WalletOut:
    return WalletOut(
        id=wallet.id,
        wallet_type=wallet.wallet_type,
        label=wallet.label,
        provider=wallet.provider,
        status=wallet.status,
        created_at=wallet.created_at,
        disconnected_at=wallet.disconnected_at,
        addresses=[
            WalletAddressOut(
                id=a.id,
                network=a.network.key,
                address=a.address,
                verification_status=a.verification_status,
                verification_method=a.verification_method,
                verified_at=a.verified_at,
            )
            for a in wallet.addresses
        ],
    )


def challenge_out(c: WalletChallenge) -> ChallengeOut:
    return ChallengeOut(
        challenge_id=c.id,
        network=c.network.key,
        address=c.address,
        message=c.message,
        signing_method=wallet_service.SIGNING_METHODS[c.network.family],
        expires_at=c.expires_at,
    )


@router.post("", response_model=WalletOut, status_code=status.HTTP_201_CREATED)
async def register_wallet(data: WalletCreate, current: Auth, db: DB, ctx: Ctx):
    """Register public addresses (unverified). Prove ownership with /connect + /verify-ownership."""
    return wallet_out(await wallet_service.create_wallet(db, current.id, data, ctx))


@router.post("/connect", response_model=ChallengeOut, status_code=status.HTTP_201_CREATED)
async def connect(data: ConnectRequest, current: Auth, request: Request, db: DB, ctx: Ctx):
    """Start an ownership check: returns a one-time message for the wallet to sign."""
    await enforce(f"challenge:user:{current.id}", get_settings().rate_limit_challenge_per_window)
    return challenge_out(await wallet_service.start_challenge(db, current.id, data, ctx))


@router.post("/verify-ownership", response_model=WalletOut)
async def verify_ownership(data: VerifyOwnershipRequest, current: Auth, db: DB, ctx: Ctx):
    return wallet_out(await wallet_service.verify_ownership(db, current.id, data, ctx))


@router.get("", response_model=list[WalletOut])
async def list_wallets(current: Auth, db: DB, include_disconnected: bool = False):
    return [
        wallet_out(w)
        for w in await wallet_service.list_wallets(db, current.id, include_disconnected)
    ]


@router.get("/{wallet_id}", response_model=WalletOut)
async def get_wallet(wallet_id: uuid.UUID, current: Auth, db: DB):
    return wallet_out(await wallet_service.get_user_wallet(db, current.id, wallet_id))


@router.delete("/{wallet_id}", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_wallet(wallet_id: uuid.UUID, current: Auth, db: DB, ctx: Ctx):
    await wallet_service.disconnect_wallet(db, current.id, wallet_id, ctx)
