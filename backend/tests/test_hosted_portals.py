"""Role boundaries and manual bidder actions through the hosted auction API."""

import time
from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from backend.auction_sim.main import create_app

PASSWORD = "hosted-portal-test"
ACCOUNT_ROLES = {
    "host": "auctioneer",
    "other-host": "auctioneer",
    "lab-admin": "admin",
    "alice": "user",
    "bob": "user",
    "outsider": "user",
}


@pytest.fixture
def portals(tmp_path):
    app = create_app(db_path=tmp_path / "hosted.sqlite3")
    with ExitStack() as stack:
        clients = {
            name: stack.enter_context(TestClient(app))
            for name in (*ACCOUNT_ROLES, "anonymous")
        }
        auth = app.state.auth
        provision = {
            "auctioneer": auth.create_auctioneer,
            "admin": auth.create_admin,
            "user": auth.register,
        }
        accounts = {}
        for name, role in ACCOUNT_ROLES.items():
            accounts[name] = provision[role](name, PASSWORD)
            response = clients[name].post(
                "/api/auth/login", json={"username": name, "password": PASSWORD, "portal": role}
            )
            assert response.status_code == 200, response.text
            assert response.json()["user"] == accounts[name]
            clients[name].headers["X-CSRF-Token"] = response.json()["csrf_token"]
        yield clients, accounts, auth.store


def auction_config():
    return {
        "item_name": "Hosted first-price sale",
        "mechanism": "first_price_sealed_bid",
        "reserve_price": 10,
        "bidders": [
            {"id": "seat-alice", "name": "Alice seat", "valuation": 100, "budget": 120},
            {"id": "seat-bob", "name": "Bob seat", "valuation": 150, "budget": 160},
        ],
    }


def hosted_form():
    return {
        "config": auction_config(),
        "bidder_usernames": {"seat-alice": "ALICE", "seat-bob": "bob"},
    }


def create_hosted(host):
    response = host.post("/api/host/runs", json=hosted_form())
    assert response.status_code == 201, response.text
    assert response.json()["kind"] == "hosted"
    return f"/api/runs/{response.json()['id']}"


def bid(seat, amount):
    return {
        "bidder_id": f"seat-{seat}",
        "action_id": f"bid-{seat}",
        "round": 1,
        "type": "bid",
        "payload": {"amount": amount},
    }


def test_wrong_portal_does_not_create_session(portals):
    clients, _, _ = portals
    anonymous = clients["anonymous"]
    for name, wrong_portal in (("host", "user"), ("alice", "admin"), ("lab-admin", "auctioneer")):
        response = anonymous.post(
            "/api/auth/login",
            json={"username": name, "password": PASSWORD, "portal": wrong_portal},
        )
        assert response.status_code == 403, response.text
        assert "set-cookie" not in response.headers
        assert anonymous.get("/api/auth/me").status_code == 401


def test_role_specific_lists_and_experiment_observers(portals):
    clients, accounts, _ = portals
    host, admin, alice = (clients[name] for name in ("host", "lab-admin", "alice"))
    for client in (admin, alice):
        assert client.post("/api/host/runs", json=hosted_form()).status_code == 403
    invalid_form = hosted_form()
    invalid_form["bidder_usernames"]["seat-bob"] = "other-host"
    assert host.post("/api/host/runs", json=invalid_form).status_code == 422
    assert host.post("/api/runs", json=auction_config()).status_code == 403

    hosted_path = create_hosted(host)
    config = auction_config()
    config["bidders"][0]["owner_user_id"] = accounts["alice"]["id"]
    response = admin.post("/api/runs", json=config)
    assert response.status_code == 201, response.text
    experiment_id = response.json()["id"]
    experiment_path = f"/api/runs/{experiment_id}"
    hosted_id = hosted_path.rsplit("/", 1)[1]
    expected = {
        "host": {hosted_id},
        "other-host": set(),
        "lab-admin": {experiment_id},
        "alice": {hosted_id, experiment_id},
        "bob": {hosted_id},
        "outsider": set(),
    }
    for name, run_ids in expected.items():
        response = clients[name].get("/api/runs")
        assert response.status_code == 200, response.text
        assert {run["id"] for run in response.json()["runs"]} == run_ids

    assert host.get(experiment_path).status_code == 404
    assert alice.post(f"{experiment_path}/actions", json=bid("alice", 72)).status_code == 403
    assert admin.post(f"{experiment_path}/execute").json()["status"] == "settled"
    for name in ("lab-admin", "other-host", "outsider"):
        client = clients[name]
        for suffix in ("", "/events", "/replay?through=1", "/export"):
            assert client.get(f"{hosted_path}{suffix}").status_code == 404
        with pytest.raises(WebSocketDisconnect) as closed:
            with client.websocket_connect(f"{hosted_path}/ws"):
                pass
        assert closed.value.code == 4404


def test_assigned_bidders_complete_and_replay_hosted_sale(portals):
    clients, _, _ = portals
    host, admin, alice, bob = (clients[name] for name in ("host", "lab-admin", "alice", "bob"))
    path = create_hosted(host)
    advance, actions = f"{path}/advance", f"{path}/actions"
    assert admin.post(advance).status_code == 404
    assert admin.post(f"{path}/execute").status_code == 404
    assert clients["other-host"].post(advance).status_code == 404
    assert alice.post(advance).status_code == 403
    response = host.post(advance)
    assert response.status_code == 200, response.text
    assert response.json()["next_actor"] == "seat-alice"
    assert host.post(advance).status_code == 422

    alice_bid = bid("alice", 72)
    bob_bid = bid("bob", 96)
    assert host.post(actions, json=alice_bid).status_code == 403
    assert bob.post(actions, json=alice_bid).status_code == 403
    assert clients["outsider"].post(actions, json=alice_bid).status_code == 404
    assert bob.post(actions, json={**bob_bid, "action_id": "early-bob"}).status_code == 422

    response = alice.post(actions, json=alice_bid)
    assert response.status_code == 200, response.text
    alice_only = response.json()
    assert alice_only["bids"] == {"seat-alice": 72}
    assert alice_only["next_actor"] == "seat-bob"
    retry = alice.post(actions, json=alice_bid)
    assert retry.status_code == 200, retry.text
    assert retry.json() == alice_only
    assert host.get(path).json()["bids"] == {}
    assert bob.get(path).json()["bids"] == {}

    response = bob.post(actions, json=bob_bid)
    assert response.status_code == 200, response.text
    assert response.json()["bids"] == {"seat-bob": 96}
    assert host.post(advance).json()["status"] == "closed"
    response = host.post(advance)
    assert response.status_code == 200, response.text
    host_final = response.json()
    assert host_final["results"] == {
        "winner_id": "seat-bob", "winning_bid": None, "revenue": None, "outcomes": []
    }
    assert host_final["bids"] == {}
    assert all(seat["valuation"] is None for seat in host_final["bidders"])
    assert host.get(f"{path}/replay").json() == host_final
    host_export = host.get(f"{path}/export").json()
    assert host_export["run"] == host_final
    assert host_export["events"][-1]["payload"] == {"results": host_final["results"]}

    alice_final = alice.get(path).json()
    assert alice_final["results"] == {
        "winner_id": "seat-bob",
        "winning_bid": None,
        "revenue": None,
        "outcomes": [{
            "bidder_id": "seat-alice", "valuation": 100, "bid": 72,
            "payment": 0, "utility": 0, "won": False,
        }],
    }
    bob_results = bob.get(path).json()["results"]
    assert bob_results["winning_bid"] == bob_results["revenue"] == 96
    assert bob_results["outcomes"][0]["payment"] == 96
    assert alice.get(f"{path}/replay").json() == alice_final
    prefix = alice.get(f"{path}/replay", params={"through": alice_only["event_count"]})
    assert prefix.json() == alice_only
    exported = alice.get(f"{path}/export").json()
    assert exported["run"] == alice_final
    events = alice.get(f"{path}/events").json()["events"]
    assert exported["events"] == events
    assert [(e["actor"], e["payload"]) for e in events if e["type"] == "bid_submitted"] == [
        ("seat-alice", {"bidder_id": "seat-alice", "amount": 72}),
        ("seat-bob", {"bidder_id": "seat-bob", "redacted": True}),
    ]
    with alice.websocket_connect(f"{path}/ws") as socket:
        assert socket.receive_json() == {"type": "events", "events": events}


def test_expired_hosted_bidder_session_cannot_view_or_submit(portals):
    clients, accounts, store = portals
    alice = clients["alice"]
    path = create_hosted(clients["host"])
    assert clients["host"].post(f"{path}/advance").status_code == 200
    with alice.websocket_connect(f"{path}/ws") as socket:
        assert socket.receive_json()["type"] == "events"
        with store.transaction() as conn:
            conn.execute(
                "UPDATE sessions SET expires_at = ? WHERE user_id = ?",
                (int(time.time()) - 1, accounts["alice"]["id"]),
            )
        assert alice.get(path).status_code == 401
        assert alice.post(f"{path}/actions", json=bid("alice", 72)).status_code == 401
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_json()
        assert closed.value.code == 4401
    assert clients["bob"].get(path).json()["next_actor"] == "seat-alice"
