"""Explicit fixture for the database in compose.dev.yaml."""

import os

from sqlalchemy import URL

from .auth import AuthService, UsernameTaken
from .storage import Store


def development_db_url(password: str) -> URL:
    # Only the dev Compose network supplies this DNS alias. Ordinary deployment
    # settings such as AUCTION_DATABASE_URL never select the seed destination.
    return URL.create(
        "postgresql+psycopg", username="auction", password=password,
        host="auction-dev-postgres", port=5432, database="auction",
    )


def ensure_test_admin(auth: AuthService) -> bool:
    try:
        auth.create_admin("admin", "admin")
    except UsernameTaken:
        return False
    return True


def main():
    url = development_db_url(os.environ["AUCTION_DEV_POSTGRES_PASSWORD"])
    store = Store(url.render_as_string(hide_password=False))
    try:
        store.initialize()
        if ensure_test_admin(AuthService(store)):
            print("Created local development administrator 'admin'.")
        else:
            print("Skipped development fixture. Username 'admin' is already in use.")
    finally:
        store.close()


if __name__ == "__main__":
    main()
