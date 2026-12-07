"""Protocol, atomicity and streaming checks at the receiver boundary."""

import sqlite3
from dataclasses import asdict

import pytest
from fastapi.testclient import TestClient

from backend.auction_sim.agents import ScriptedBidder, make_message, observe
from backend.auction_sim.main import create_app
from backend.auction_sim.models import RunConfig
from backend.auction_sim.receiver import Receiver
from backend.auction_sim.storage import Store


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "receiver.sqlite3")) as client:
        client.app.state.auth.create_admin("receiver-admin", "Correct-Horse-42!")
        login = client.post(
            "/api/auth/login",
            json={"username": "receiver-admin", "password": "Correct-Horse-42!"},
        )
        assert login.status_code == 200
        client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        yield client


@pytest.fixture
def receiver(client):
    return client.app.state.receiver


@pytest.fixture
def run(receiver):
    return receiver.create(
        RunConfig(
            item_name="Test item",
            reserve_price=10,
            bidders=[
                {"id": "alice", "name": "Alice", "valuation": 100, "budget": 100},
                {"id": "bob", "name": "Bob", "valuation": 90, "budget": 50},
            ],
        )
    )


def message(run, kind="open", sender="auctioneer", **changes):
    return {
        "message_id": "test-message",
        "session_id": run["id"],
        "sender": sender,
        "recipient": "receiver",
        "round": 1,
        "type": kind,
        "payload": {},
        **changes,
    }


@pytest.mark.parametrize(
    "changes,actor",
    [
        ({"session_id": "another-session"}, "auctioneer"),
        ({"round": 2}, "auctioneer"),
        ({"recipient": "alice"}, "auctioneer"),
        ({"payload": {"unexpected": True}}, "auctioneer"),
        ({"type": "unknown"}, "auctioneer"),
        ({}, "alice"),  # Auctioneer impersonation.
        ({"sender": "ghost"}, "ghost"),
    ],
)
def test_invalid_messages_are_logged_without_transition(receiver, run, changes, actor):
    result = receiver.receive(run["id"], message(run, **changes), actor=actor)
    assert not result["accepted"]
    assert result["state"]["status"] == "created"
    assert result["state"]["event_count"] == 2
    assert result["state"]["responded"] == []
    events = receiver.events(run["id"])
    assert events[-1]["type"] == "message_rejected"
    assert events[-1]["payload"]["redacted"] is True
    assert receiver.execute(run["id"])["status"] == "settled"
    assert receiver.export(run["id"])["events"][1]["payload"]["message"] == message(run, **changes)


def test_duplicate_message_is_idempotent_but_changed_reuse_is_rejected(receiver, run):
    raw = message(run)
    first = receiver.receive(run["id"], raw, actor="auctioneer")
    again = receiver.receive(run["id"], raw, actor="auctioneer")
    assert first["accepted"] and again["accepted"] and again["duplicate"]
    assert again["state"] == first["state"]
    changed = receiver.receive(run["id"], {**raw, "type": "close"}, actor="auctioneer")
    assert not changed["accepted"]
    assert changed["state"]["status"] == "collecting"
    assert changed["state"]["event_count"] == 3


def test_invalid_bid_does_not_consume_turn(receiver, run):
    receiver.advance(run["id"])
    for number, amount in enumerate([-1, True, 1.5, "80", 101]):
        rejected = receiver.receive(
            run["id"],
            message(
                run,
                "bid",
                "alice",
                message_id=f"invalid-{number}",
                payload={"amount": amount},
            ),
            actor="alice",
        )
        assert not rejected["accepted"]
        assert rejected["state"]["responded"] == []
        assert rejected["state"]["next_actor"] == "alice"
    assert receiver.advance(run["id"])["responded"] == ["alice"]


def test_out_of_order_bid_and_early_close_rejected(receiver, run):
    receiver.advance(run["id"])
    bid = receiver.receive(
        run["id"],
        message(
            run,
            "bid",
            "bob",
            payload={"amount": 40},
        ),
        actor="bob",
    )
    close = receiver.receive(
        run["id"],
        message(
            run,
            "close",
            message_id="early-close",
        ),
        actor="auctioneer",
    )
    assert not bid["accepted"] and not close["accepted"]
    assert receiver.get(run["id"])["status"] == "collecting"


def test_agent_observation_contains_only_own_private_information(receiver, run):
    receiver.advance(run["id"])
    receiver.advance(run["id"])
    with receiver.store.reader() as conn:
        state = receiver.store.state(conn, run["id"])
    own = asdict(observe(state, "bob"))
    assert own["valuation"] == 90 and own["budget"] == 50
    assert "bids" not in own and "bidders" not in own and "responded" not in own
    assert "alice" not in str(own)


def test_rule_notes_follow_the_strategy_that_generated_each_bid(client, receiver, run):
    class ExperimentBidder(ScriptedBidder):
        def act(self, observation):
            if observation.actor == "alice":
                return make_message(observation, "bid", {"amount": 1})
            return super().act(observation)

    receiver.bidder = ExperimentBidder()
    base = f"/api/runs/{run['id']}"
    assert client.post(base + "/execute").json()["bids"] == {"alice": 1}
    events = client.get(base + "/export").json()["events"]
    custom = next(event for event in events if event["actor"] == "alice")
    assert "decision_note" not in custom
    builtin = next(event for event in events if event["actor"] == "bob")
    assert builtin["decision_note"] == {
        "source": "rule",
        "text": "80% of valuation 90, rounded down, is 72. This exceeds the budget of 50.",
    }


def test_failed_event_write_rolls_back_snapshot(receiver, run, monkeypatch):
    original_append = receiver.store.append

    def fail_after_write(*args, **kwargs):
        original_append(*args, **kwargs)
        raise sqlite3.OperationalError("simulated disk failure")

    monkeypatch.setattr(receiver.store, "append", fail_after_write)
    with pytest.raises(sqlite3.OperationalError):
        receiver.advance(run["id"])
    assert receiver.get(run["id"]) == run
    assert len(receiver.events(run["id"])) == 1


def test_admin_websocket_reconnect_cursor_and_audit(client, receiver, run):
    receiver.advance(run["id"])
    receiver.advance(run["id"])
    with client.websocket_connect(f"/api/runs/{run['id']}/ws?after=2") as ws:
        packet = ws.receive_json()
        assert packet["type"] == "events"
        assert [event["seq"] for event in packet["events"]] == [3]
        assert packet["events"][0]["payload"] == {"bidder_id": "alice", "amount": 80}
        receiver.advance(run["id"])
        packet = ws.receive_json()
        assert packet["events"][0]["seq"] == 4


def test_export_requires_settlement_and_contains_audit(client, receiver, run):
    assert client.get(f"/api/runs/{run['id']}/export").status_code == 422
    receiver.execute(run["id"])
    response = client.get(f"/api/runs/{run['id']}/export")
    assert response.status_code == 200
    assert "attachment" in response.headers["content-disposition"]
    audit = response.json()
    bid_event = next(e for e in audit["events"] if e["type"] == "bid_submitted")
    assert bid_event["payload"]["amount"] == 80


def test_sessions_are_isolated(receiver, run):
    other = receiver.create(
        RunConfig(
            item_name="Other",
            bidders=[
                {"id": "alice", "name": "Alice", "valuation": 20, "budget": 20},
                {"id": "bob", "name": "Bob", "valuation": 10, "budget": 10},
            ],
        )
    )
    receiver.execute(run["id"])
    assert receiver.get(other["id"]) == other


def test_oversized_event_cursor_returns_validation_error(client, run):
    response = client.get(f"/api/runs/{run['id']}/events?after={10**100}")
    assert response.status_code == 422


def test_history_number_backfill_preserves_original_runs_and_replay(client, receiver, run):
    config = {"bidders": run["bidders"]}
    legacy = RunConfig(**config, item_name="GPU time allocation", reserve_price=35)
    older = receiver.create(legacy)
    custom = receiver.create(RunConfig(**config, item_name="GPU time allocation for physics"))
    newer = receiver.create(legacy)
    base = f"/api/runs/{older['id']}"
    settled = client.post(base + "/execute").json()
    audit_events = client.get(base + "/events").json()["events"]

    # Rebuild only the metadata introduced by this migration, as on an old installation.
    with receiver.store.transaction() as conn:
        conn.execute("DROP TABLE experiment_numbers")
    reopened = Store(receiver.store.path)
    try:
        reopened.initialize()
        reopened.initialize()
        restored = Receiver(reopened)
        directory = {r["id"]: r["experiment_name"] for r in restored.list_runs()}
        assert directory[older["id"]] == "experiment 1"
        assert directory[newer["id"]] == "experiment 2"
        assert directory[custom["id"]] == "GPU time allocation for physics"
        assert client.get(base + "/replay").json() == settled
        assert client.get(base + "/export").json()["events"] == audit_events
        assert settled["reserve_price"] == 35
        assert settled["item_name"] == "GPU time allocation"
        assert audit_events[0]["payload"]["config"]["item_name"] == settled["item_name"]
        with reopened.reader() as conn:
            snapshot = reopened.state(conn, older["id"])
        assert "experiment_name" not in snapshot
        assert observe(snapshot, "alice").item_name == settled["item_name"]

        response = client.post("/api/runs", json=config)
        assert response.status_code == 201, response.text
        new = response.json()
        assert (new["item_name"], new["reserve_price"]) == ("item", 0)
        assert new["experiment_name"] == "experiment 3"
        assert client.get("/api/runs").json()["runs"][0] == new
        assert restored.advance(new["id"])["experiment_name"] == "experiment 3"
        # Removing the most recently created run must not recycle its public number.
        with reopened.transaction() as conn:
            conn.execute("DELETE FROM messages WHERE run_id = ?", (new["id"],))
            conn.execute("DELETE FROM events WHERE run_id = ?", (new["id"],))
            conn.execute("DELETE FROM runs WHERE id = ?", (new["id"],))
        reopened.initialize()
        assert restored.get(newer["id"])["experiment_name"] == "experiment 2"
        assert restored.create(RunConfig(**config))["experiment_name"] == "experiment 4"
    finally:
        reopened.close()
