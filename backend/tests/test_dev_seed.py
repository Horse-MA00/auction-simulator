"""The dev Compose command owns the fixed fixture and targets its own database."""

import pytest
from fastapi.testclient import TestClient

from backend.auction_sim.dev_seed import development_db_url, ensure_test_admin
from backend.auction_sim.main import create_app


def admin_login(client, password="admin"):
    return client.post(
        "/api/auth/login",
        json={"username": "admin", "password": password, "portal": "admin"},
    )


@pytest.mark.parametrize("old_flag", [None, "true"])
def test_web_startup_never_seeds(tmp_path, monkeypatch, old_flag):
    if old_flag is None:
        monkeypatch.delenv("AUCTION_SEED_TEST_ADMIN", raising=False)
    else:
        monkeypatch.setenv("AUCTION_SEED_TEST_ADMIN", old_flag)
    with TestClient(create_app(db_path=tmp_path / "seed.sqlite3")) as client:
        assert admin_login(client).status_code == 401


def test_seed_destination_is_independent_of_application_settings(monkeypatch):
    monkeypatch.setenv("AUCTION_DATABASE_URL", "postgresql://elsewhere/production")
    url = development_db_url("local-dev-pass")
    assert (url.host, url.port, url.database, url.username) == (
        "auction-dev-postgres", 5432, "auction", "auction"
    )
    assert url.password == "local-dev-pass"


def test_fixture_is_idempotent_across_restart(tmp_path):
    database = tmp_path / "seed.sqlite3"
    for expected in (True, False):
        with TestClient(create_app(db_path=database)) as client:
            assert ensure_test_admin(client.app.state.auth) is expected
            assert admin_login(client).status_code == 200


def test_existing_username_keeps_role_and_password(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "seed.sqlite3")) as client:
        response = client.post(
            "/api/auth/register", json={"username": "admin", "password": "other-pass"}
        )
        assert response.status_code == 201
        assert ensure_test_admin(client.app.state.auth) is False
        assert admin_login(client).status_code == 401
        response = client.post(
            "/api/auth/login",
            json={"username": "admin", "password": "other-pass", "portal": "user"},
        )
        assert response.status_code == 200
        assert response.json()["user"]["role"] == "user"
