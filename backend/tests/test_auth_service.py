"""Persistence/security checks independent of HTTP and browser presentation."""

import secrets
import sqlite3
import time

import pytest

from backend.auction_sim.auth import (
    PASSWORDS,
    AuthError,
    AuthService,
    InvalidCredentials,
    RateLimited,
    UsernameTaken,
    token_hash,
)
from backend.auction_sim.storage import Store

PASSWORD = "test-password-42"


@pytest.fixture
def auth(tmp_path):
    store = Store(tmp_path / "authentication.sqlite3")
    store.initialize()
    yield AuthService(store)
    store.close()


def test_password_and_session_secrets_are_not_stored_plaintext(auth):
    user = auth.create_admin("Alice", PASSWORD)
    session = auth.login("ALICE", PASSWORD)
    assert user == {"id": user["id"], "username": "alice", "role": "admin"}
    assert auth.authenticate(session["token"])["user"] == user
    with auth.store.reader() as conn:
        stored_user = conn.execute("SELECT * FROM users WHERE id = ?", (user["id"],)).fetchone()
        stored_session = conn.execute("SELECT * FROM sessions").fetchone()
    assert stored_user["password_hash"].startswith("$argon2id$")
    assert PASSWORD not in stored_user["password_hash"]
    assert stored_session["token_hash"] == token_hash(session["token"])
    assert stored_session["token_hash"] != session["token"]
    assert session["expires_at"] > int(time.time())
    assert session["token"] != session["csrf_token"]


def test_logout_revokes_persisted_session(auth):
    auth.create_admin("alice", PASSWORD)
    session = auth.login("alice", PASSWORD)
    reopened = AuthService(Store(auth.store.path))
    assert reopened.authenticate(session["token"]) is not None
    reopened.logout(session["token"])
    assert auth.authenticate(session["token"]) is None
    reopened.store.close()


def test_expired_session_rejected(auth):
    auth.create_admin("alice", PASSWORD)
    session = auth.login("alice", PASSWORD)
    with auth.store.transaction() as conn:
        conn.execute("UPDATE sessions SET expires_at = ?", (int(time.time()) - 1,))
    assert auth.authenticate(session["token"]) is None
    assert auth.authenticate("x" * 43) is None
    assert auth.authenticate("not-a-token") is None
    assert auth.authenticate(None) is None


def test_username_uniqueness_case_insensitive(auth):
    assert auth.create_admin("Alice", PASSWORD)["role"] == "admin"
    with pytest.raises(UsernameTaken):
        auth.create_admin("ALICE", PASSWORD)
    with auth.store.reader() as conn:
        assert conn.execute("SELECT COUNT(*) AS count FROM users").one()["count"] == 1


def test_password_spaces_are_preserved(auth):
    auth.create_admin("alice", " " + PASSWORD + " ")
    with pytest.raises(InvalidCredentials):
        auth.login("alice", PASSWORD)
    assert auth.login("alice", " " + PASSWORD + " ")["user"]["username"] == "alice"


def test_incorrect_and_unknown_credentials(auth):
    auth.create_admin("alice", PASSWORD)
    for username, password in [("alice", "wrong-password"), ("nobody", PASSWORD)]:
        with pytest.raises(InvalidCredentials, match="Invalid username or password"):
            auth.login(username, password)


def test_rate_limit_survives_service_restart(auth):
    for _ in range(10):
        with pytest.raises(InvalidCredentials):
            auth.login("nobody", PASSWORD, remote_key="test-client")
    reopened = AuthService(Store(auth.store.path))
    with pytest.raises(RateLimited) as limited:
        reopened.login("nobody", PASSWORD, remote_key="test-client")
    assert 1 <= limited.value.retry_after <= 300
    reopened.store.close()


@pytest.mark.parametrize(
    "username,password",
    [("ab", PASSWORD), ("a/b", PASSWORD), ("alice", "tiny"), ("alice", "a" * 21)],
)
def test_create_admin_rejects_invalid_input(auth, username, password):
    with pytest.raises(AuthError):
        auth.create_admin(username, password)
    with auth.store.reader() as conn:
        assert conn.execute("SELECT id FROM users").fetchone() is None


def test_existing_sqlite_runs_survive_new_schema_initialization(tmp_path):
    path = tmp_path / "existing.sqlite3"
    with sqlite3.connect(path) as original:
        original.execute(
            "CREATE TABLE runs (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, state TEXT NOT NULL)"
        )
        original.execute("INSERT INTO runs VALUES ('legacy', '2026-10-01', '{}')")
    store = Store(path)
    store.initialize()
    with store.reader() as conn:
        assert conn.execute("SELECT id FROM runs").fetchone()["id"] == "legacy"
    assert AuthService(store).create_admin("alice", PASSWORD)["role"] == "admin"
    store.close()


def test_upgrading_role_database_grants_lab_access_only_to_existing_admins(tmp_path):
    path = tmp_path / "before-lab.sqlite3"
    usernames = ("former-bidder", "former-host", "researcher")
    tokens = {name: secrets.token_urlsafe(32) for name in usernames}
    password_hash = PASSWORDS.hash(PASSWORD)
    with sqlite3.connect(path) as legacy:
        legacy.executescript("""
            CREATE TABLE users (
                id TEXT PRIMARY KEY, username TEXT UNIQUE, password_hash TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin', 'user')), created_at TEXT NOT NULL
            );
            CREATE TABLE sessions (
                token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                csrf_token TEXT NOT NULL, expires_at INTEGER NOT NULL
            );
            CREATE TABLE auctioneer_accounts (user_id TEXT PRIMARY KEY REFERENCES users(id));
        """)
        for name in usernames:
            role = "admin" if name == "researcher" else "user"
            legacy.execute("INSERT INTO users VALUES (?, ?, ?, ?, '2026-10-01')",
                           (name, name, password_hash, role))
            legacy.execute("INSERT INTO sessions VALUES (?, ?, 'csrf', ?)",
                           (token_hash(tokens[name]), name, int(time.time()) + 600))
        legacy.execute("INSERT INTO auctioneer_accounts VALUES ('former-host')")

    store = Store(path)
    try:
        store.initialize()
        auth = AuthService(store)
        for name in usernames[:2]:
            assert auth.authenticate(tokens[name]) is None
            with pytest.raises(InvalidCredentials):
                auth.login(name, PASSWORD)
            with pytest.raises(UsernameTaken):
                auth.create_admin(name, PASSWORD)
        user = auth.authenticate(tokens["researcher"])["user"]
        assert user == {"id": "researcher", "username": "researcher", "role": "admin"}
        assert auth.login("researcher", PASSWORD)["user"] == user

        with store.reader() as conn:
            assert conn.execute("SELECT COUNT(*) AS count FROM users").one()["count"] == 3
            assert conn.execute("SELECT user_id FROM auctioneer_accounts").one()["user_id"] == (
                "former-host"
            )
    finally:
        store.close()
