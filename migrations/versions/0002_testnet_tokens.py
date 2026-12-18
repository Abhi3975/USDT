"""Seed testnet USDT test tokens (disabled and unverified, like every other entry).

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-19
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Checked on-chain on 2026-12-19: both report symbol USDT and 6 decimals. They have no value and
# are NOT issued by Tether, so they are classified test_token.
TOKENS = [
    (
        "ethereum-sepolia",
        "0xaA8E23Fb1079EA71e0a56F48a2aA51851D8433D0",
        "USDT",
        "Test USDT (Sepolia faucet)",
        "Sepolia testnet faucet (no value)",
        "Faucet-mintable Sepolia test token used by Aave V3 testnet. Not issued by Tether.",
    ),
    (
        "tron-nile",
        "TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf",
        "USDT",
        "Test USDT (Nile)",
        "TRON Nile testnet (no value)",
        "Nile testnet USDT from the Nile faucet. Not issued by Tether.",
    ),
]


def upgrade() -> None:
    conn = op.get_bind()
    for network, contract, symbol, name, issuer, notes in TOKENS:
        conn.execute(
            sa.text(
                "INSERT INTO token_registry (id, network_id, contract_address, symbol, name, decimals, "
                "classification, issuer, enabled, notes) SELECT gen_random_uuid(), id, :contract, :symbol, "
                ":name, 6, 'test_token', :issuer, false, :notes FROM blockchain_networks WHERE key = :network"
            ),
            dict(
                network=network,
                contract=contract,
                symbol=symbol,
                name=name,
                issuer=issuer,
                notes=notes,
            ),
        )


def downgrade() -> None:
    op.execute(
        "DELETE FROM token_registry WHERE contract_address IN "
        "('0xaA8E23Fb1079EA71e0a56F48a2aA51851D8433D0', 'TXYZopYRdj2D9XRtbG411XZZ3kM5VkAeBf')"
    )
