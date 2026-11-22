"""Local administrator provisioning and recovery. Never prints passwords.

Run after app.init_db. Password input is interactive by default, or stdin for
the local launcher. Existing administrators are never reset by bootstrap.
"""
from __future__ import annotations

import argparse
from getpass import getpass
import sys

from sqlalchemy import select, update

from app.accounts import audit, bootstrap_admin, password_hash
from app.db import AccountSession, AccountUser, Course, SessionLocal


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("bootstrap-admin", "reset-password"))
    parser.add_argument("--username", required=True)
    parser.add_argument("--password-stdin", action="store_true")
    parser.add_argument("--claim-unowned", action="store_true")
    args = parser.parse_args()
    try:
        password = (sys.stdin.readline().rstrip("\r\n") if args.password_stdin else
                    getpass("New password (10+ characters): "))
        with SessionLocal.begin() as db:
            if args.action == "bootstrap-admin":
                user, created = bootstrap_admin(db, args.username, password)
                if args.claim_unowned:
                    db.execute(update(Course).where(Course.owner_id.is_(None)).values(owner_id=user.id))
                print("Administrator created." if created else "Existing administrator preserved.")
            else:
                user = db.scalar(select(AccountUser).where(AccountUser.username == args.username.strip().lower())
                                 .with_for_update())
                if user is None:
                    print("Account not found.")
                    return 1
                user.password_hash = password_hash(password)
                user.must_change_password = True
                # Local recovery also enables the named account, without changing role.
                user.active = True
                from datetime import UTC, datetime
                db.execute(update(AccountSession).where(AccountSession.user_id == user.id)
                           .values(revoked_at=datetime.now(UTC)))
                audit(db, None, user.id, "LOCAL_PASSWORD_RECOVERY")
                print("Password reset; all previous sessions revoked.")
        return 0
    except Exception as error:
        print("Account operation failed: " + type(error).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
