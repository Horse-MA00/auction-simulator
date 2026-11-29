"""Experiment Lab entry points, authorization and existing database compatibility."""

import json

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.auction_sim.main import create_app

PASSWORD = "Correct-Horse-42!"
CONFIG = {
    "item_name": "Research auction",
    "bidders": [
        {"id": "a", "name": "Alpha", "valuation": 100, "budget": 100},
        {"id": "b", "name": "Bravo", "valuation": 120, "budget": 120},
    ],
}


@pytest.fixture
def clients(tmp_path):
    app = create_app(db_path=tmp_path / "access.sqlite3")
    with TestClient(app) as admin, TestClient(app) as anonymous:
        app.state.auth.create_admin("researcher", PASSWORD)
        result = admin.post(
            "/api/auth/login", json={"username": "researcher", "password": PASSWORD}
        )
        assert result.status_code == 200
        admin.headers["X-CSRF-Token"] = result.json()["csrf_token"]
        yield admin, anonymous


def test_single_lab_entry_point_and_removed_apis(clients):
    admin, _ = clients
    assert admin.get("/").status_code == admin.get("/admin").status_code == 200
    for path in ("/auctioneer", "/bidder", "/api/admin/users"):
        assert admin.get(path).status_code == 404
    for path in ("/api/auth/register", "/api/host/runs", "/api/runs/missing/actions"):
        assert admin.post(path, json={}).status_code == 404
    assigned = {**CONFIG["bidders"][0], "owner_user_id": "old-assignment"}
    assert (
        admin.post(
            "/api/runs", json={**CONFIG, "bidders": [assigned, CONFIG["bidders"][1]]}
        ).status_code
        == 422
    )


def test_anonymous_cannot_read_or_mutate_experiments(clients):
    admin, anonymous = clients
    run = admin.post("/api/runs", json=CONFIG).json()
    base = f"/api/runs/{run['id']}"
    assert anonymous.get("/api/health").status_code == 200
    for path in ("/api/auth/me", "/api/runs", "/api/lab/catalog", "/api/lab/strategies"):
        assert anonymous.get(path).status_code == 401
    for suffix in ("", "/events", "/replay?through=1", "/export", "/agent-attempts"):
        assert anonymous.get(base + suffix).status_code == 401
    for suffix in ("/execute", "/advance"):
        assert anonymous.post(base + suffix).status_code == 401
    with pytest.raises(WebSocketDisconnect) as closed:
        with anonymous.websocket_connect(base + "/ws"):
            pass
    assert closed.value.code == 4401


def test_origin_csrf_and_session_revocation(clients):
    admin, anonymous = clients
    origin = {"Origin": "https://untrusted.example"}
    assert anonymous.post("/api/auth/login", json={}, headers=origin).status_code == 403
    for headers in (origin, {"X-CSRF-Token": ""}, {b"X-CSRF-Token": b"\xff\xfe"}):
        assert admin.post("/api/runs", json=CONFIG, headers=headers).status_code == 403
    run = admin.post("/api/runs", json=CONFIG).json()
    ws = f"/api/runs/{run['id']}/ws"
    with pytest.raises(WebSocketDisconnect) as closed:
        with admin.websocket_connect(ws, headers=origin):
            pass
    assert closed.value.code == 4403
    with admin.websocket_connect(ws) as stream:
        assert stream.receive_json()["events"][0]["type"] == "auction_created"
        assert admin.post("/api/auth/logout").status_code == 200
        with pytest.raises(WebSocketDisconnect) as revoked:
            stream.receive_json()
        assert revoked.value.code == 4401
    assert admin.get("/api/auth/me").status_code == 401


def persist_old_run(client, run_id, hosted):
    store = client.app.state.receiver.store
    with store.transaction() as conn:
        state = store.state(conn, run_id)
        event = store.events(conn, run_id)[0]
        for config in (state, event["payload"]["config"]):
            config["bidders"][0]["owner_user_id"] = "former-participant"
            if hosted:
                config.update(kind="hosted", host_id="former-host")
        conn.execute("UPDATE runs SET state=? WHERE id=?", (json.dumps(state), run_id))
        conn.execute(
            "UPDATE events SET data=? WHERE run_id=? AND seq=1", (json.dumps(event), run_id)
        )


def test_old_hosted_runs_inaccessible_without_deleting_history(clients):
    admin, _ = clients
    run_id = admin.post("/api/runs", json=CONFIG).json()["id"]
    persist_old_run(admin, run_id, hosted=True)
    base = f"/api/runs/{run_id}"
    assert admin.get("/api/runs").json()["runs"] == []
    for suffix in ("", "/events", "/replay?through=1", "/export", "/agent-attempts"):
        assert admin.get(base + suffix).status_code == 404
    for suffix in ("/advance", "/execute"):
        assert admin.post(base + suffix).status_code == 404
    with pytest.raises(WebSocketDisconnect) as closed:
        with admin.websocket_connect(base + "/ws"):
            pass
    assert closed.value.code == 4404
    store = admin.app.state.receiver.store
    with store.reader() as conn:
        assert store.state(conn, run_id)["kind"] == "hosted"
        assert len(store.events(conn, run_id)) == 1


def test_old_scripted_run_with_assigned_seats_still_settles_and_replays(clients):
    admin, _ = clients
    run_id = admin.post("/api/runs", json=CONFIG).json()["id"]
    persist_old_run(admin, run_id, hosted=False)
    base = f"/api/runs/{run_id}"
    result = admin.post(base + "/execute")
    assert result.status_code == 200, result.text
    run = result.json()
    assert run["bids"] == {"a": 80, "b": 96}
    assert run == admin.get(base + "/replay").json()
    assert admin.get(base + "/replay?through=1").json()["results"] is None
    audit = admin.get(base + "/export").json()
    assert audit["run"] == run
    assert audit["events"] == admin.get(base + "/events").json()["events"]
    assert "owner_user_id" not in json.dumps(audit)
