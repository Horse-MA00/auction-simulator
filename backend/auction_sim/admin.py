"""Explicit, local privileged-account provisioning. Passwords never appear in argv."""

import argparse
import getpass
import os

from .auth import AuthError, AuthService
from .storage import Store


def main():
    parser = argparse.ArgumentParser(description="Provision privileged Auction Lab accounts")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create", help="Create a new admin (prompts for its password)")
    create.add_argument("username")
    promote = commands.add_parser(
        "promote", help="Promote an existing user and revoke its sessions"
    )
    promote.add_argument("username")
    create_host = commands.add_parser(
        "create-auctioneer", help="Create an auctioneer (prompts for its password)"
    )
    create_host.add_argument("username")
    promote_host = commands.add_parser(
        "promote-auctioneer", help="Grant an existing bidder auctioneer access and revoke sessions"
    )
    promote_host.add_argument("username")
    args = parser.parse_args()
    location = os.environ.get("AUCTION_DATABASE_URL") or os.environ.get(
        "AUCTION_DB_PATH", "data/auction.sqlite3"
    )
    store = Store(location)
    try:
        store.initialize()
        auth = AuthService(store)
        is_auctioneer = args.command.endswith("-auctioneer")
        if args.command in ("create", "create-auctioneer"):
            label = "Auctioneer" if is_auctioneer else "Admin"
            password = getpass.getpass(f"{label} password (5–20 characters): ")
            confirmation = getpass.getpass("Repeat password: ")
            if password != confirmation:
                parser.error("Passwords do not match")
            provision = auth.create_auctioneer if is_auctioneer else auth.create_admin
            user = provision(args.username, password)
        else:
            promote_account = auth.promote_auctioneer if is_auctioneer else auth.promote
            user = promote_account(args.username)
        label = "Auctioneer" if is_auctioneer else "Administrator"
        print(f"{label} ready: {user['username']}")
    except AuthError as exc:
        parser.error(str(exc))
    finally:
        store.close()


if __name__ == "__main__":
    main()
