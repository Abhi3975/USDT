"""Operator commands.

    uv run python -m app.cli create-admin admin@example.com

Reads the password from ADMIN_PASSWORD, or prompts for it. Promotes the user if they exist.
"""

import argparse
import asyncio
import getpass
import os
import sys

from sqlalchemy import select

from app.core.security import hash_password
from app.db.session import dispose_engine, get_sessionmaker
from app.models import AuditLog, User
from app.models.enums import UserRole
from app.services.auth_service import normalize_email


async def create_admin(email: str, password: str | None) -> None:
    email = normalize_email(email)
    async with get_sessionmaker()() as db:
        user = await db.scalar(select(User).where(User.email == email))
        if user is None:
            if not password or len(password) < 12:
                sys.exit("A password of at least 12 characters is required for a new admin")
            user = User(email=email, password_hash=hash_password(password), role=UserRole.ADMIN)
            db.add(user)
            action = "admin.created"
        else:
            user.role = UserRole.ADMIN
            action = "admin.promoted"
        await db.flush()
        db.add(
            AuditLog(
                action=action, target_type="user", target_id=str(user.id), details={"via": "cli"}
            )
        )
        await db.commit()
        print(f"{action}: {email} ({user.id})")
    await dispose_engine()


def main() -> None:
    parser = argparse.ArgumentParser(prog="app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("create-admin", help="create or promote an administrator")
    p.add_argument("email")
    args = parser.parse_args()
    if args.command == "create-admin":
        password = os.environ.get("ADMIN_PASSWORD")
        if password is None and sys.stdin.isatty():
            password = (
                getpass.getpass("Password (leave empty to promote an existing user): ") or None
            )
        asyncio.run(create_admin(args.email, password))


if __name__ == "__main__":
    main()
