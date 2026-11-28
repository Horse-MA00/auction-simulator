from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from backend.auction_sim.dynamic import DutchAuction, EnglishAuction, JapaneseAuction
from backend.auction_sim.errors import InvalidAction
from backend.auction_sim.main import create_app
from backend.auction_sim.models import Message


def initial(auction, *, start=0, reserve=0, step=10, cap=100):
    return {
        "id": "demo",
        "status": "created",
        "round": 1,
        "responded": [],
        "bids": {},
        "results": None,
        "mechanism": auction.name,
        "start_price": start,
        "reserve_price": reserve,
        "price_step": step,
        "max_price": cap,
        "bidders": [
            {"id": bidder, "budget": 100, "valuation": value}
            for bidder, value in zip(("a", "b", "c"), (60, 100, 80), strict=True)
        ],
    }


def action(auction, state, kind, *, sender=None, round=None, **payload):
    sender = sender or auction.next_actor(state)
    message = Message(
        message_id=f"{len(state['bids'])}:{sender}:{kind}",
        session_id=state["id"],
        round=round or state["round"],
        sender=sender,
        type=kind,
        payload=payload,
    )
    event_type, payload, visibility = auction.validate_action(state, message)
    auction.apply(state, event_type, payload)
    return {"type": event_type, "payload": payload, "visibility": visibility}


def settle(auction, state):
    action(auction, state, "close")
    action(auction, state, "settle")
    assert auction.next_actor(state) is None
    return state["results"]


def test_english_raise_reopens_all_challengers_and_keeps_public_price():
    auction = EnglishAuction()
    state = initial(auction, reserve=50, start=50, step=10, cap=80)
    action(auction, state, "open")
    with pytest.raises(InvalidAction, match="minimum"):
        action(auction, state, "bid", amount=49)
    action(auction, state, "pass")  # a
    event = action(auction, state, "bid", amount=50)  # b
    assert auction.public_event_payload(event) == {"bidder_id": "b", "amount": 50}
    assert auction.next_actor(state) == "a"
    assert auction.observe_fields(state, "a")["minimum_bid"] == 60
    with pytest.raises(InvalidAction, match="maximum"):
        action(auction, state, "bid", amount=81)
    assert state["round"] == 2
    action(auction, state, "bid", amount=80)  # a
    action(auction, state, "pass")  # b
    action(auction, state, "pass")  # c
    assert settle(auction, state)["revenue"] == 80
    assert state["results"]["outcomes"][0]["utility"] == -20


def test_dutch_freezes_same_tick_and_evaluates_reserve_before_closing():
    auction = DutchAuction()
    state = initial(auction, start=100, reserve=93, step=10)
    action(auction, state, "open")
    for _ in range(3):
        action(auction, state, "wait")
    with pytest.raises(InvalidAction, match="Expected auctioneer action: tick"):
        action(auction, state, "close")
    action(auction, state, "tick")
    assert state["current_price"] == 93
    assert state["round"] == 2
    with pytest.raises(InvalidAction, match="Stale"):
        action(auction, state, "accept", round=1)
    event = action(auction, state, "accept")
    assert auction.public_event_payload(event) is None
    assert auction.observe_fields(state, "b")["current_price"] == 93
    assert auction.observe_fields(state, "b")["leader_id"] is None
    action(auction, state, "accept")
    action(auction, state, "wait")
    action(auction, state, "tick")
    result = settle(auction, state)
    assert (result["winner_id"], result["revenue"]) == ("a", 93)
    assert [row["payment"] for row in result["outcomes"]] == [93, 0, 0]


def test_dutch_does_not_sell_when_nobody_accepts_the_floor():
    auction = DutchAuction()
    state = initial(auction, start=93, reserve=93)
    action(auction, state, "open")
    for _ in range(3):
        action(auction, state, "wait")
    action(auction, state, "tick")
    assert settle(auction, state)["winner_id"] is None
    assert state["results"]["revenue"] == 0


def test_japanese_dropouts_reveal_price_after_tick_and_exits_are_irrevocable():
    auction = JapaneseAuction()
    state = initial(auction, start=10, reserve=10, step=10)
    action(auction, state, "open")
    pending = action(auction, state, "drop_out")
    assert auction.public_event_payload(pending) is None
    assert auction.observe_fields(state, "b")["active_bidders"] == ("a", "b", "c")
    assert auction.observe_fields(state, "b")["public_history"] == ()
    action(auction, state, "stay")
    action(auction, state, "stay")
    event = action(auction, state, "tick")
    assert auction.public_event_payload(event)["dropped_out"] == ["a"]
    assert auction.observe_fields(state, "b")["public_history"] == (("a", 10),)
    assert auction.observe_fields(state, "b")["active_bidders"] == ("b", "c")
    with pytest.raises(InvalidAction, match="scheduled actor"):
        action(auction, state, "stay", sender="a")
    action(auction, state, "drop_out")  # b
    action(auction, state, "stay")  # c
    action(auction, state, "tick")
    result = settle(auction, state)
    assert (result["winner_id"], result["revenue"]) == ("c", 20)
    projected = auction.results_view(result, {"a"}, ["a", "b", "c"])
    assert projected["revenue"] == 20
    assert [row["bidder_id"] for row in projected["outcomes"]] == ["a"]


def test_japanese_all_exit_atomically_uses_the_previous_price_or_no_sale():
    auction = JapaneseAuction()
    previous = initial(auction, start=90, reserve=90, step=10)
    action(auction, previous, "open")
    no_previous = deepcopy(previous)
    for _ in range(3):
        action(auction, previous, "stay")
    action(auction, previous, "tick")

    for state, winner, price in ((previous, "a", 90), (no_previous, None, None)):
        for _ in range(3):
            action(auction, state, "drop_out")
        action(auction, state, "tick")
        result = settle(auction, state)
        assert (result["winner_id"], result["winning_bid"]) == (winner, price)


def test_common_value_comes_from_separate_true_state_only_at_settlement():
    auction = JapaneseAuction()
    state = initial(auction, start=15, reserve=15, step=40)
    state["value_model"] = "common_value_average"
    for bidder, signal in zip(state["bidders"], (15, 75, 80), strict=True):
        bidder["signal"] = signal
    action(auction, state, "open")
    action(auction, state, "drop_out")
    action(auction, state, "stay")
    action(auction, state, "stay")
    action(auction, state, "tick")
    assert auction.observe_fields(state, "b")["public_history"] == (("a", 15),)
    action(auction, state, "drop_out")
    action(auction, state, "stay")
    action(auction, state, "tick")
    result = settle(auction, state)
    assert result["outcomes"][2]["payment"] == 55
    assert result["outcomes"][2]["valuation"] == 56
    assert result["outcomes"][2]["utility"] == 1


def _session(client, username, *, register=False):
    action = "register" if register else "login"
    response = client.post(
        f"/api/auth/{action}", json={"username": username, "password": "clock-review"}
    )
    assert response.status_code in (200, 201), response.text
    data = response.json()
    client.headers["X-CSRF-Token"] = data["csrf_token"]
    return data["user"]


def test_clock_restarts_with_pending_actions_and_keeps_role_specific_history(tmp_path):
    database = tmp_path / "clock.sqlite3"
    app = create_app(db_path=database)
    with TestClient(app) as admin, TestClient(app) as viewer:
        app.state.auth.create_admin("clock-admin", "clock-review")
        _session(admin, "clock-admin")
        user = _session(viewer, "clock-viewer", register=True)
        config = {
            "item_name": "Clock privacy",
            "mechanism": "japanese_auction",
            "reserve_price": 10,
            "price_step": 10,
            "max_price": 50,
            "bidders": [
                {"id": "a", "name": "A", "valuation": 5, "budget": 100},
                {
                    "id": "b",
                    "name": "B",
                    "valuation": 20,
                    "budget": 100,
                    "owner_user_id": user["id"],
                },
                {"id": "c", "name": "C", "valuation": 45, "budget": 100},
            ],
        }
        created = admin.post("/api/runs", json=config)
        assert created.status_code == 201, created.text
        path = f"/api/runs/{created.json()['id']}"
        for _ in range(2):
            response = admin.post(f"{path}/advance")
            assert response.status_code == 200, response.text
        pending_seq = response.json()["event_count"]
        admin_event = admin.get(f"{path}/events").json()["events"][-1]
        assert admin_event["payload"] == {"bidder_id": "a", "decision": "drop_out"}
        viewer_event = viewer.get(f"{path}/events").json()["events"][-1]
        assert viewer_event["payload"] == {"bidder_id": "a", "redacted": True}
        pending_view = viewer.get(path).json()
        assert pending_view["active_bidders"] == ["a", "b", "c"]

    app = create_app(db_path=database)
    with TestClient(app) as admin, TestClient(app) as viewer, TestClient(app) as outsider:
        _session(admin, "clock-admin")
        _session(viewer, "clock-viewer")
        _session(outsider, "unassigned", register=True)
        assert viewer.get(path).json() == pending_view
        result = admin.post(f"{path}/execute")
        assert result.status_code == 200, result.text
        assert result.json()["results"]["winner_id"] == "c"
        live = viewer.get(path).json()
        assert live["bidders"][0]["valuation"] is None
        assert live["results"]["winning_bid"] == 30
        assert [row["bidder_id"] for row in live["results"]["outcomes"]] == ["b"]
        assert viewer.get(f"{path}/replay").json() == live
        assert viewer.get(f"{path}/replay?through={pending_seq}").json() == pending_view
        events = viewer.get(f"{path}/events").json()["events"]
        ticks = [event["payload"] for event in events if event["type"] == "clock_tick_resolved"]
        assert ticks[0]["dropped_out"] == ["a"]
        assert ticks[0]["price"] == 10
        assert next(event for event in events if event["seq"] == pending_seq) == viewer_event
        assert viewer.get(f"{path}/export").json()["events"] == events
        with viewer.websocket_connect(f"{path}/ws") as stream:
            assert stream.receive_json()["events"] == events
        for suffix in ("", "/events", "/replay", "/export"):
            assert outsider.get(f"{path}{suffix}").status_code == 404
