"""The admin/admin test account is opt-in, idempotent and blocked on public deployments."""

import pytest
from fastapi.testclient import TestClient

from backend.auction_sim.main import create_app

FLAG = "AUCTION_SEED_TEST_ADMIN"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in (FLAG, "RENDER_EXTERNAL_URL", "AUCTION_COOKIE_SECURE"):
        monkeypatch.delenv(name, raising=False)


def admin_login(client, password="admin"):
    return client.post(
        "/api/auth/login",
        json={"username": "admin", "password": password, "portal": "admin"},
    )


def test_test_admin_is_not_created_by_default(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "seed.sqlite3")) as client:
        assert admin_login(client).status_code == 401


@pytest.mark.parametrize("value", ["true", "1", "TRUE", "yes"])
def test_flag_creates_admin_with_admin_password(tmp_path, monkeypatch, value):
    monkeypatch.setenv(FLAG, value)
    with TestClient(create_app(db_path=tmp_path / "seed.sqlite3")) as client:
        response = admin_login(client)
        assert response.status_code == 200, response.text
        assert response.json()["user"]["role"] == "admin"
        assert admin_login(client, password="wrong").status_code == 401


def test_restart_keeps_one_admin_account(tmp_path, monkeypatch):
    monkeypatch.setenv(FLAG, "true")
    database = tmp_path / "seed.sqlite3"
    for _ in range(2):
        with TestClient(create_app(db_path=database)) as client:
            assert admin_login(client).status_code == 200
            app = client.app
    users = [user for user in app.state.auth.list_users() if user["username"] == "admin"]
    assert len(users) == 1


def test_existing_admin_username_is_left_unchanged(tmp_path, monkeypatch):
    database = tmp_path / "seed.sqlite3"
    with TestClient(create_app(db_path=database)) as client:
        registered = client.post(
            "/api/auth/register", json={"username": "admin", "password": "other-pass"}
        )
        assert registered.status_code == 201
    monkeypatch.setenv(FLAG, "true")
    with TestClient(create_app(db_path=database)) as client:
        # The pre-existing ordinary account keeps its password and is not promoted.
        assert admin_login(client).status_code == 401
        users = {user["username"]: user for user in client.app.state.auth.list_users()}
        assert users["admin"]["role"] == "user"


@pytest.mark.parametrize(
    ("name", "value"),
    [("RENDER_EXTERNAL_URL", "https://example.onrender.com"), ("AUCTION_COOKIE_SECURE", "true")],
)
def test_flag_is_refused_on_public_deployments(tmp_path, monkeypatch, name, value):
    monkeypatch.setenv(FLAG, "true")
    monkeypatch.setenv(name, value)
    with pytest.raises(RuntimeError, match="local testing only"):
        create_app(db_path=tmp_path / "seed.sqlite3")
