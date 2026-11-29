"""Exact XOR allocation, validation, and experiment replay."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend.auction_sim.combinatorial import CombinatorialAuction, winning_packages
from backend.auction_sim.errors import InvalidAction
from backend.auction_sim.main import create_app
from backend.auction_sim.models import Message


def package(*items, amount):
    return {"item_ids": list(items), "amount": amount}


def test_xor_allocation_is_exact_and_accepts_only_one_choice_per_bidder():
    offers = {
        "alice": [package("a", "b", amount=100), package("c", amount=15)],
        "bob": [package("a", amount=60)],
        "charlie": [package("b", amount=60)],
    }
    assert winning_packages(["a", "b", "c"], list(offers), offers, reserve=0) == {
        "alice": offers["alice"][1],
        "bob": offers["bob"][0],
        "charlie": offers["charlie"][0],
    }
    assert winning_packages(["a", "b", "c"], ["alice"], offers, reserve=0) == {
        "alice": offers["alice"][0],
    }


def test_xor_reserve_and_ties_use_bidder_and_item_order():
    offers = {
        "alice": [package("b", amount=25), package("a", amount=25)],
        "bob": [package("b", amount=25), package("a", amount=25)],
        "charlie": [package("a", "b", amount=50), package("c", amount=0)],
    }
    assert winning_packages(["a", "b", "c"], list(offers), offers, reserve=0) == {
        "alice": offers["alice"][1],
        "bob": offers["bob"][0],
    }
    assert winning_packages(["a", "b", "c"], list(offers), offers, reserve=26) == {
        "charlie": offers["charlie"][0],
    }
    assert winning_packages(["a", "b", "c"], list(offers), offers, reserve=51) == {}


@pytest.mark.parametrize(
    "offers",
    [
        [],
        [package(amount=10)],
        [package("a", amount=101)],
        [package("a", "a", amount=50)],
        [package("a", "unknown", amount=50)],
        [package("a", "b", amount=50), package("b", "a", amount=60)],
    ],
)
def test_illegal_packages_are_rejected_before_allocation(offers):
    run = {
        "id": "experiment",
        "status": "collecting",
        "round": 1,
        "responded": [],
        "bidders": [{"id": "alice", "budget": 100}],
        "items": [{"id": "a"}, {"id": "b"}],
    }
    message = Message(
        message_id="alice-packages",
        session_id=run["id"],
        sender="alice",
        type="package_bids",
        payload={"bids": offers},
    )
    with pytest.raises((InvalidAction, ValidationError)):
        CombinatorialAuction().validate_action(run, message)
    assert not run["responded"]


def test_xor_http_execution_replay_and_package_bids(tmp_path):
    app = create_app(tmp_path / "xor.sqlite3")
    password = "bundle-test-password"
    with TestClient(app) as admin:
        app.state.auth.create_admin("administrator", password)
        login = admin.post(
            "/api/auth/login", json={"username": "administrator", "password": password}
        )
        assert login.status_code == 200, login.text
        admin.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        created = admin.post(
            "/api/runs",
            json={
                "item_name": "Package allocation experiment",
                "mechanism": "xor_combinatorial",
                "items": [{"id": "a", "name": "Item A"}, {"id": "b", "name": "Item B"}],
                "bidders": [
                    {
                        "id": "alice",
                        "name": "Alice",
                        "valuation": 125,
                        "budget": 130,
                        "bundle_values": [package("a", "b", amount=125)],
                    },
                    {
                        "id": "bob",
                        "name": "Bob",
                        "valuation": 75,
                        "budget": 80,
                        "bundle_values": [package("a", amount=75)],
                    },
                    {
                        "id": "charlie",
                        "name": "Charlie",
                        "valuation": 77,
                        "budget": 80,
                        "bundle_values": [package("b", amount=77)],
                    },
                ],
            },
        )
        assert created.status_code == 201, created.text
        path = f"/api/runs/{created.json()['id']}"
        response = admin.post(f"{path}/execute")
        assert response.status_code == 200, response.text
        result = response.json()["results"]
        assert result["allocations"] == [
            {"bidder_id": "bob", "item_ids": ["a"]},
            {"bidder_id": "charlie", "item_ids": ["b"]},
        ]
        expected_bob = {
            "bidder_id": "bob",
            "allocated_items": ["a"],
            "valuation": 75,
            "bid": 60,
            "payment": 60,
            "utility": 15,
            "won": True,
        }
        assert result["revenue"] == 121
        assert result["outcomes"][1] == expected_bob
        assert result["outcomes"][0]["payment"] == 0

        view = admin.get(path).json()
        assert view["results"] == result
        assert view["package_bids"]["bob"] == [package("a", amount=60)]
        assert admin.get(f"{path}/replay").json() == view
        assert admin.get(f"{path}/replay?through=1").json()["results"] is None
        events = admin.get(f"{path}/events").json()["events"]
        assert events[-1]["payload"]["results"] == result
        assert admin.get(f"{path}/export").json()["events"] == events
