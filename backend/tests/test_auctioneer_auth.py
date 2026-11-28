"""Auctioneer provisioning, legacy account compatibility and portal checks."""

import sqlite3

import pytest

from backend.auction_sim.auth import AuthError, AuthService, InvalidCredentials, PortalMismatch
from backend.auction_sim.storage import Store

PASSWORD = "role-test-password"


@pytest.fixture
def auth(tmp_path):
    store = Store(tmp_path / "portals.sqlite3")
    store.initialize()
    yield AuthService(store)
    store.close()


def test_privileged_portals_require_account_role_and_valid_password(auth):
    user = auth.register("bidder", PASSWORD)
    host = auth.create_auctioneer("host", PASSWORD)
    with pytest.raises(InvalidCredentials):
        auth.login("host", "wrong", expected_role="admin")
    with pytest.raises(PortalMismatch, match="auctioneer entrance"):
        auth.login("host", PASSWORD, expected_role="admin")
    with auth.store.reader() as conn:
        assert conn.execute("SELECT * FROM sessions").fetchone() is None
    session = auth.login("host", PASSWORD, expected_role="auctioneer")
    assert session["user"] == host
    assert auth.authenticate(session["token"])["user"] == host
    assert auth.find_bidder_accounts([" BIDDER "]) == {"bidder": user}
    with pytest.raises(AuthError, match="registered bidder"):
        auth.find_bidder_accounts(["bidder", "host"])


def test_role_changes_revoke_sessions_without_changing_account_identity(auth):
    user = auth.register("bidder", PASSWORD)
    bidder_session = auth.login("bidder", PASSWORD)
    assert auth.promote_auctioneer("bidder") == {**user, "role": "auctioneer"}
    assert auth.authenticate(bidder_session["token"]) is None
    host_session = auth.login("bidder", PASSWORD)
    assert auth.list_users() == [{**user, "role": "auctioneer"}]
    assert auth.promote("bidder") == {**user, "role": "admin"}
    assert auth.authenticate(host_session["token"]) is None
    assert auth.login("bidder", PASSWORD, expected_role="admin")["user"]["id"] == user["id"]
    with pytest.raises(AuthError, match="administrator"):
        auth.promote_auctioneer("bidder")


def test_startup_adds_host_grants_without_revoking_existing_sessions(auth):
    user = auth.register("legacy-bidder", PASSWORD)
    session = auth.login("legacy-bidder", PASSWORD)
    path = auth.store.path
    auth.store.close()
    with sqlite3.connect(path) as legacy:
        legacy.execute("DROP TABLE auctioneer_accounts")

    reopened = Store(path)
    try:
        reopened.initialize()
        reopened_auth = AuthService(reopened)
        assert reopened_auth.authenticate(session["token"])["user"] == user
        assert reopened_auth.promote_auctioneer("legacy-bidder")["id"] == user["id"]
    finally:
        reopened.close()
