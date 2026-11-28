"""Payment rules of the sealed-bid mechanisms, checked through the public HTTP API.

The scripted bidders bid floor(0.8 * valuation), so with valuations 100, 120 and 90 the
sealed bids are always alpha 80, bravo 96 and charlie 72.
"""

import pytest
from fastapi.testclient import TestClient

from backend.auction_sim.main import create_app
from backend.auction_sim.mechanisms import MECHANISMS

FIRST, SECOND, ALL_PAY = "first_price_sealed_bid", "second_price_sealed_bid", "all_pay_sealed_bid"


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "mechanisms.sqlite3")) as active:
        active.app.state.auth.create_admin("test-admin", "Correct-Horse-42!")
        response = active.post(
            "/api/auth/login", json={"username": "test-admin", "password": "Correct-Horse-42!"}
        )
        assert response.status_code == 200, response.text
        active.headers["X-CSRF-Token"] = response.json()["csrf_token"]
        yield active


def configuration():
    return {
        "item_name": "Mechanism comparison item",
        "reserve_price": 0,
        "bidders": [
            {"id": "alpha", "name": "Alpha", "valuation": 100, "budget": 100},
            {"id": "bravo", "name": "Bravo", "valuation": 120, "budget": 120},
            {"id": "charlie", "name": "Charlie", "valuation": 90, "budget": 90},
        ],
    }


def create_run(client, config=None):
    response = client.post("/api/runs", json=config or configuration())
    assert response.status_code == 201, response.text
    return response.json()


def execute(client, run_id):
    response = client.post(f"/api/runs/{run_id}/execute")
    assert response.status_code == 200, response.text
    return response.json()


def outcomes(run):
    return {row["bidder_id"]: row for row in run["results"]["outcomes"]}


def run_with(client, mechanism, *, reserve_price=0, bidders=None):
    config = configuration()
    config["mechanism"] = mechanism
    config["reserve_price"] = reserve_price
    if bidders is not None:
        config["bidders"] = bidders
    created = create_run(client, config)
    assert created["mechanism"] == mechanism
    return execute(client, created["id"])


def payments(run):
    return {bidder_id: row["payment"] for bidder_id, row in outcomes(run).items()}


def test_all_pay_revenue_can_exceed_one_billion(client):
    bidders = [
        {"id": name, "name": name, "valuation": 1_000_000_000, "budget": 1_000_000_000}
        for name in ("alpha", "bravo")
    ]
    run = run_with(client, ALL_PAY, bidders=bidders)
    assert payments(run) == {"alpha": 800_000_000, "bravo": 800_000_000}
    assert run["results"]["revenue"] == 1_600_000_000

    path = f"/api/runs/{run['id']}"
    for url in (path, f"{path}/replay"):
        response = client.get(url)
        assert response.status_code == 200
        assert response.json()["results"] == run["results"]

    listed = client.get("/api/runs")
    assert listed.status_code == 200
    [listed_run] = listed.json()["runs"]
    assert listed_run["id"] == run["id"]
    assert listed_run["results"] == run["results"]


def utilities(run):
    return {bidder_id: row["utility"] for bidder_id, row in outcomes(run).items()}


def test_every_schema_mechanism_has_rules():
    assert set(MECHANISMS) == {
        FIRST, SECOND, ALL_PAY,
        "english_auction", "dutch_auction", "japanese_auction", "xor_combinatorial",
    }


def test_mechanism_defaults_to_first_price_and_rejects_unknown_names(client):
    assert create_run(client)["mechanism"] == FIRST
    config = configuration()
    config["mechanism"] = "english_ascending"
    assert client.post("/api/runs", json=config).status_code == 422


@pytest.mark.parametrize(
    ("mechanism", "expected"),
    [
        (FIRST, {"alpha": 80, "bravo": 80, "charlie": 90}),
        (SECOND, {"alpha": 80, "bravo": 120, "charlie": 90}),
        (ALL_PAY, {"alpha": 80, "bravo": 51, "charlie": 90}),
    ],
)
def test_per_bidder_strategies_drive_real_execution(client, mechanism, expected):
    config = configuration()
    config.update(mechanism=mechanism, value_max=150)
    config["bidders"][1]["strategy"] = "equilibrium"
    config["bidders"][2]["strategy"] = "truthful"
    run = create_run(client, config)
    assert execute(client, run["id"])["bids"] == expected


def test_uniform_equilibrium_rejects_an_incompatible_reserve(client):
    config = configuration()
    config.update(reserve_price=50, value_max=150)
    config["bidders"][0]["strategy"] = "equilibrium"
    assert client.post("/api/runs", json=config).status_code == 422


def test_robust_bid_is_deterministic_and_budget_feasible(client):
    config = configuration()
    config.update(reserve_price=5, value_max=150)
    config["bidders"][0].update(strategy="robust", budget=55)
    runs = [execute(client, create_run(client, config)["id"]) for _ in range(2)]
    bid = runs[0]["bids"]["alpha"]
    assert 5 <= bid <= 55
    assert runs[0]["bids"] == runs[1]["bids"]


@pytest.mark.parametrize(("strategy", "price"), [("signal_update", 55), ("signal_fixed", 63)])
def test_scripted_japanese_common_value_benchmark(client, strategy, price):
    config = configuration()
    config.update(
        mechanism="japanese_auction",
        value_model="common_value_average",
        price_step=1,
        max_price=100,
    )
    for bidder, signal in zip(config["bidders"], (15, 75, 80), strict=True):
        bidder.update(valuation=1, budget=100, strategy=strategy, signal=signal)
    completed = execute(client, create_run(client, config)["id"])
    assert completed["results"]["winner_id"] == "charlie"
    assert completed["results"]["winning_bid"] == price
    assert outcomes(completed)["charlie"]["utility"] == 56 - price


@pytest.mark.parametrize(
    ("mechanism", "expected_payments", "expected_utilities", "revenue"),
    [
        (
            FIRST,
            {"alpha": 0, "bravo": 96, "charlie": 0},
            {"alpha": 0, "bravo": 24, "charlie": 0},
            96,
        ),
        (
            SECOND,
            {"alpha": 0, "bravo": 80, "charlie": 0},
            {"alpha": 0, "bravo": 40, "charlie": 0},
            80,
        ),
        (
            ALL_PAY,
            {"alpha": 80, "bravo": 96, "charlie": 72},
            {"alpha": -80, "bravo": 24, "charlie": -72},
            248,
        ),
    ],
)
def test_same_bids_settle_under_each_payment_rule(
    client, mechanism, expected_payments, expected_utilities, revenue
):
    run = run_with(client, mechanism)
    assert run["bids"] == {"alpha": 80, "bravo": 96, "charlie": 72}
    assert run["results"]["winner_id"] == "bravo"
    assert run["results"]["winning_bid"] == 96
    assert payments(run) == expected_payments
    assert utilities(run) == expected_utilities
    assert run["results"]["revenue"] == revenue


@pytest.mark.parametrize("mechanism", [FIRST, SECOND, ALL_PAY])
@pytest.mark.parametrize("reserve_price", [0, 85, 96, 97])
def test_revenue_and_utility_identities_hold(client, mechanism, reserve_price):
    run = run_with(client, mechanism, reserve_price=reserve_price)
    rows = outcomes(run)
    valuations = {b["id"]: b["valuation"] for b in run["bidders"]}
    assert run["results"]["revenue"] == sum(row["payment"] for row in rows.values())
    for bidder_id, row in rows.items():
        assert row["utility"] == valuations[bidder_id] * row["won"] - row["payment"]
        if mechanism != ALL_PAY and not row["won"]:
            assert row["payment"] == 0
    assert sum(row["won"] for row in rows.values()) == (1 if reserve_price <= 96 else 0)


def test_second_price_pays_reserve_when_it_exceeds_the_runner_up(client):
    run = run_with(client, SECOND, reserve_price=90)
    assert run["results"]["winner_id"] == "bravo"
    assert payments(run) == {"alpha": 0, "bravo": 90, "charlie": 0}
    assert run["results"]["revenue"] == 90


def test_second_price_with_a_single_bid_pays_the_reserve(client):
    bidders = [
        {"id": "alpha", "name": "Alpha", "valuation": 100, "budget": 10},  # abstains
        {"id": "bravo", "name": "Bravo", "valuation": 120, "budget": 120},
    ]
    run = run_with(client, SECOND, reserve_price=30, bidders=bidders)
    assert run["bids"] == {"bravo": 96}
    assert payments(run) == {"alpha": 0, "bravo": 30}


def test_second_price_tie_goes_to_earlier_bidder_at_the_tied_price(client):
    bidders = [
        {"id": "alpha", "name": "Alpha", "valuation": 120, "budget": 200},
        {"id": "bravo", "name": "Bravo", "valuation": 120, "budget": 200},
        {"id": "charlie", "name": "Charlie", "valuation": 50, "budget": 200},
    ]
    run = run_with(client, SECOND, bidders=bidders)
    assert run["results"]["winner_id"] == "alpha"
    assert payments(run) == {"alpha": 96, "bravo": 0, "charlie": 0}
    assert utilities(run)["alpha"] == 24


@pytest.mark.parametrize("mechanism", [FIRST, SECOND])
def test_no_sale_charges_nobody_in_winner_pay_formats(client, mechanism):
    run = run_with(client, mechanism, reserve_price=100)
    assert run["results"]["winner_id"] is None
    assert run["results"]["winning_bid"] is None
    assert set(payments(run).values()) == {0}
    assert run["results"]["revenue"] == 0


def test_all_pay_charges_submitted_bids_even_without_a_sale(client):
    run = run_with(client, ALL_PAY, reserve_price=100)
    assert run["results"]["winner_id"] is None
    assert payments(run) == {"alpha": 80, "bravo": 96, "charlie": 72}
    assert utilities(run) == {"alpha": -80, "bravo": -96, "charlie": -72}
    assert run["results"]["revenue"] == 248


def test_all_pay_abstaining_bidder_pays_nothing(client):
    bidders = configuration()["bidders"]
    bidders[0]["budget"] = 10  # alpha cannot afford 80 and abstains
    run = run_with(client, ALL_PAY, bidders=bidders)
    assert run["bids"] == {"bravo": 96, "charlie": 72}
    assert outcomes(run)["alpha"]["bid"] is None
    assert payments(run) == {"alpha": 0, "bravo": 96, "charlie": 72}
    assert run["results"]["revenue"] == 168


@pytest.mark.parametrize("mechanism", [FIRST, SECOND, ALL_PAY])
def test_final_replay_matches_live_settlement(client, mechanism):
    run = run_with(client, mechanism, reserve_price=85)
    replayed = client.get(f"/api/runs/{run['id']}/replay")
    assert replayed.status_code == 200
    assert replayed.json()["results"] == run["results"]
    assert replayed.json()["mechanism"] == mechanism
    before_settlement = client.get(f"/api/runs/{run['id']}/replay?through={run['event_count'] - 1}")
    assert before_settlement.json()["results"] is None
