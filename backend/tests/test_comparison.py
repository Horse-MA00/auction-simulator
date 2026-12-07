"""Paired experiments use the same private valuations, positions and public observations."""
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.auction_sim.main import create_app

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
TRIALS = "/api/lab/comparison/trials"


@pytest.fixture
def owner(tmp_path):
    app = create_app(tmp_path / "compare.sqlite3")
    with TestClient(app) as client:
        credentials = dict(username="researcher", password="local-test-only")
        app.state.auth.create_admin(**credentials)
        response = client.post("/api/auth/login", json=credentials)
        client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
        yield client


def strategy(client, kind, filename):
    result = client.post("/api/lab/strategies", json={
        "kind": kind, "name": "Sample", "source": (EXAMPLES / filename).read_text()
    })
    assert result.status_code == 201, result.text
    return result.json()["id"]


def design(mechanism="first_price_sealed_bid", **fields):
    return {"request_id": str(uuid4()), "mechanism": mechanism,
            "scenario_index": 0, "seed": 73, **fields}


@pytest.mark.parametrize("mechanism,payment", [
    ("first_price_sealed_bid", 823), ("second_price_sealed_bid", 459),
    ("all_pay_sealed_bid", 1482),
])
def test_baseline_and_uploaded_best_response_use_matched_scenario(owner, mechanism, payment):
    asset = strategy(owner, "python", "sealed_strategy.py")
    baseline = owner.post(TRIALS, json=design(mechanism))
    uploaded = owner.post(TRIALS, json=design(mechanism, agent_id=asset))
    assert baseline.status_code == uploaded.status_code == 200, uploaded.text
    assert baseline.json()["completed"] is True
    assert uploaded.json()["completed"] is True
    assert baseline.json()["revenue"] == payment
    assert baseline.json()["efficiency"] == 1
    baseline_state, uploaded_state = [
        owner.get("/api/runs/" + result.json()["run_id"]).json() for result in (baseline, uploaded)
    ]
    assert baseline_state["item_name"] == uploaded_state["item_name"] == "item"
    assert [b["valuation"] for b in uploaded_state["bidders"]] == [574, 251, 1029]
    assert baseline_state["bidders"][1:] == uploaded_state["bidders"][1:]


def test_failed_provider_preserves_run_and_excludes_numeric_outcomes(owner, monkeypatch):
    asset = strategy(owner, "markdown", "Agent.md")
    def fail(*args, **kwargs):
        raise ValueError("OpenAI quota or rate limit reached")
    monkeypatch.setattr("backend.auction_sim.receiver.run_external", fail)
    response = owner.post(TRIALS, json=design(agent_id=asset, api_key="dummy-key", model="model"))
    assert response.status_code == 200, response.text
    row = response.json()
    assert row["completed"] is False and "quota" in row["error"]
    assert row["utility"] is row["revenue"] is row["efficiency"] is None
    state = owner.get("/api/runs/" + row["run_id"]).json()
    assert state["llm_model"] == "model" and state["max_llm_calls"] == 1
    assert state["status"] == "collecting"
    assert "dummy-key" not in response.text


def test_retried_trial_reuses_settlement_and_caps_provider_calls(owner, monkeypatch):
    asset = strategy(owner, "markdown", "Agent.md")
    calls = []

    def provider(*args, **kwargs):
        calls.append(True)
        return {"type": "bid", "payload": {"amount": 700}}

    monkeypatch.setattr("backend.auction_sim.receiver.run_external", provider)
    form = design(agent_id=asset, api_key="local-test-key")
    first = owner.post(TRIALS, json=form)
    retry = owner.post(TRIALS, json=form)
    mismatch = owner.post(TRIALS, json={**form, "scenario_index": 1})
    assert first.status_code == retry.status_code == 200, retry.text
    assert first.json() == retry.json() and len(calls) == 1
    assert mismatch.status_code == 409
