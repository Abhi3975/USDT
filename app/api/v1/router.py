from fastapi import APIRouter

from app.api.v1 import (
    admin,
    auth,
    balances,
    notifications,
    registry,
    transactions,
    users,
    wallets,
)

api_router = APIRouter(prefix="/api/v1")
api_router.include_router(auth.router)
api_router.include_router(users.router)
api_router.include_router(wallets.router)
api_router.include_router(balances.router)
api_router.include_router(registry.router)
api_router.include_router(transactions.router)
api_router.include_router(notifications.router)
api_router.include_router(admin.router)
