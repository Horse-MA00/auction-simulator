"""Sequential campaign transport, restart, turn claims and DeepSeek request tests."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.auction_sim import sequential, sequential_api
from backend.auction_sim.main import create_app
from backend.tests.test_postgres import postgres_url as postgres_url

PATH = "/api/lab/sequential/runs"
PASSWORD = "campaign-test-pass"
SECRET = "test-key-never-store-this"


def login(client, name):
    response = client.post("/api/auth/login", json={"username": name, "password": PASSWORD})
    assert response.status_code == 200
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]


def design(**updates):
    return {
        "request_id": str(uuid4()), "seed": 42, "chance": 80, "policy": "fixed_80",
        "checkpoint": True, **updates,
    }


@pytest.fixture
def clients(tmp_path):
    app = create_app(tmp_path / "sequential.sqlite3")
    with ExitStack() as stack:
        logged_in = []
        for name in ("owner", "peer"):
            client = stack.enter_context(TestClient(app))
            app.state.auth.create_admin(name, PASSWORD)
            login(client, name)
            logged_in.append(client)
        yield *logged_in, stack.enter_context(TestClient(app))


def test_owner_scope_csrf_and_idempotent_start(clients):
    owner, peer, anonymous = clients
    form = design()
    assert anonymous.post(PATH, json=form).status_code == 401
    assert owner.post(PATH, json=form, headers={"X-CSRF-Token": ""}).status_code == 403
    first = owner.post(PATH, json=form)
    assert first.status_code == 201
    state = first.json()
    path = f"{PATH}/{state['id']}"
    assert (state["round"], state["balance"], state["total_utility"]) == (9, 100, 225)
    assert len(state["history"]) == 8 and all(r["inherited"] for r in state["history"])
    assert owner.post(PATH, json=form).json() == state
    assert owner.post(PATH, json={**form, "chance": 40}).status_code == 409
    assert peer.post(PATH, json=form).json()["id"] != state["id"]
    assert peer.get(path).status_code == 404
    assert anonymous.get(path).status_code == 401
    action = {"expected_round": 9}
    assert peer.post(path + "/advance", json=action).status_code == 404
    denied = owner.post(path + "/advance", json=action, headers={"X-CSRF-Token": ""})
    assert denied.status_code == 403
    assert owner.get(path).json() == state
    for overrides in ({"chance": 41}, {"seed": True}, {"checkpoint": 0}, {"url": "other"}):
        assert owner.post(PATH, json={**form, **overrides}).status_code == 422


def test_intermediate_chances_reach_the_forecast_and_bidder_prompt(clients):
    owner, _, _ = clients
    for chance in (50, 60, 70):
        response = owner.post(PATH, json=design(policy="deepseek", chance=chance))
        assert response.status_code == 201
        state = response.json()
        assert state["chance"] == chance
        assert state["forecast"][-1]["highest_rival_bid_distribution"] == [
            {"amount": 70, "probability_pct": chance},
            {"amount": 110, "probability_pct": 100 - chance},
        ]
        prompt = sequential_api.deepseek_request(state)
        last_round = json.loads(prompt["messages"][1]["content"])["forecast"][-1]
        assert f"70 credits with a {chance}% chance" in last_round
        assert f"110 credits with a {100 - chance}% chance" in last_round


@pytest.mark.parametrize("db", ["sqlite", "postgresql"])
def test_concurrent_progress_and_restart_preserve_all_rounds(tmp_path, request, db):
    database = tmp_path / "local.sqlite3" if db == "sqlite" else request.getfixturevalue(
        "postgres_url"
    )
    first_app = create_app(database)
    form = design(checkpoint=False, policy="dp")
    with TestClient(first_app) as client:
        first_app.state.auth.create_admin("researcher", PASSWORD)
        login(client, "researcher")
        with ThreadPoolExecutor(max_workers=4) as pool:
            created = list(pool.map(lambda _: client.post(PATH, json=form), range(4)))
        assert [r.status_code for r in created] == [201] * 4
        assert len({r.json()["id"] for r in created}) == 1
        path = f"{PATH}/{created[0].json()['id']}"
        with ThreadPoolExecutor(max_workers=4) as pool:
            steps = list(pool.map(
                lambda _: client.post(path + "/advance", json={"expected_round": 1}), range(4)
            ))
        assert sorted(r.status_code for r in steps) == [200, 409, 409, 409]
        partial = client.get(path).json()
        assert len(partial["history"]) == 1
    with TestClient(create_app(database)) as client:
        login(client, "researcher")
        assert client.post(PATH, json=form).json() == partial
        for current in range(2, 11):
            reply = client.post(path + "/advance", json={"expected_round": current})
            assert reply.status_code == 200
        completed = reply.json()
        assert completed == client.get(path).json()
        assert completed["round"] == 11 and completed["valuation"] is None
        ledger = completed["history"]
        assert [row["round"] for row in ledger] == list(range(1, 11))
        assert all(not row["inherited"] for row in ledger)
        assert sum(row["payment"] for row in ledger) == 500 - completed["balance"]
        assert sum(row["utility"] for row in ledger) == completed["total_utility"]
        assert client.post(path + "/advance", json={"expected_round": 11}).status_code == 409


def test_deepseek_claim_and_recovery(clients, monkeypatch, tmp_path):
    owner, _, _ = clients
    state = owner.post(PATH, json=design(policy="deepseek")).json()
    assert state["model"] == "deepseek-flash"
    assert state["prompt_version"] == sequential_api.PROMPT_VERSION
    path = f"{PATH}/{state['id']}"
    action = {"expected_round": 9, "api_key": SECRET}
    assert owner.post(path + "/advance", json={"expected_round": 9}).status_code == 422
    called = []
    entered, release = Event(), Event()

    def provider(obs, key, version):
        assert key == SECRET and obs["round"] == 9 and "seed" not in obs
        assert version == state["prompt_version"]
        called.append(True)
        entered.set()
        assert release.wait(5)
        return None

    monkeypatch.setattr(sequential_api, "call_deepseek", provider)
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(owner.post, path + "/advance", json=action)
        try:
            assert entered.wait(5)
            assert owner.get(path).json() == state
            assert owner.post(path + "/advance", json=action).status_code == 409
        finally:
            release.set()
        result = pending.result()
    assert result.status_code == 200 and result.json()["round"] == 10
    assert result.json()["history"][-1]["bid"] is None
    assert not result.json()["history"][-1]["inherited"]
    assert owner.post(path + "/advance", json=action).status_code == 409
    assert len(called) == 1
    assert SECRET not in result.text
    assert SECRET.encode() not in (tmp_path / "sequential.sqlite3").read_bytes()


def test_invalid_provider_decision_preserves_turn_and_releases_claim(clients, monkeypatch):
    owner, _, _ = clients
    state = owner.post(PATH, json=design(policy="deepseek")).json()
    path = f"{PATH}/{state['id']}"
    action = {"expected_round": 9, "api_key": SECRET}
    bids = iter([999, 65])
    monkeypatch.setattr(sequential_api, "call_deepseek", lambda *args: next(bids))
    invalid = owner.post(path + "/advance", json=action)
    assert invalid.status_code == 422 and SECRET not in invalid.text
    assert owner.get(path).json() == state
    result = owner.post(path + "/advance", json=action)
    assert result.status_code == 200
    assert result.json()["history"][-1]["payment"] == 50


def test_expired_worker_cannot_overwrite_a_recovered_turn(clients, monkeypatch):
    owner, _, _ = clients
    state = owner.post(PATH, json=design(policy="deepseek")).json()
    path = f"{PATH}/{state['id']}"
    action = {"expected_round": 9, "api_key": SECRET}
    entered, release = Event(), Event()

    def late_provider(obs, key, version):
        entered.set()
        assert release.wait(5)
        return 80

    monkeypatch.setattr(sequential_api, "call_deepseek", late_provider)
    with ThreadPoolExecutor() as pool:
        late = pool.submit(owner.post, path + "/advance", json=action)
        try:
            assert entered.wait(5)
            with owner.app.state.receiver.store.transaction() as conn:
                conn.execute("UPDATE sequential_runs SET claimed_at=0 WHERE id=?", (state["id"],))
            monkeypatch.setattr(sequential_api, "call_deepseek", lambda *args: None)
            recovered = owner.post(path + "/advance", json=action)
            assert recovered.status_code == 200
        finally:
            release.set()
        assert late.result().status_code == 409
    assert owner.get(path).json() == recovered.json()
    assert recovered.json()["history"][-1]["bid"] is None


def mock_provider(monkeypatch, raw, status=200):
    calls = []

    class Connection:
        def __init__(self, host, timeout):
            assert host == "api.deepseek.com" and timeout > 0

        def request(self, method, path, body, headers):
            assert method == "POST" and path == "/chat/completions"
            assert headers["Authorization"] == "Bearer " + SECRET
            calls.append(json.loads(body))

        def getresponse(self):
            self.status = status
            return self

        def read(self, size):
            return raw[:size]

        def close(self):
            pass

    monkeypatch.setattr(sequential_api.http.client, "HTTPSConnection", Connection)
    return calls


def completion(content, reason="stop"):
    choice = {"message": {"content": content}, "finish_reason": reason}
    return json.dumps({"choices": [choice]}).encode()


@pytest.mark.parametrize("stored_version", [sequential_api.LEGACY_PROMPT_VERSION, None])
def test_historical_campaign_sends_its_original_prompt(clients, monkeypatch, stored_version):
    owner, _, _ = clients
    form = design(policy="deepseek")
    run = owner.post(PATH, json=form).json()
    run_id = run["id"]
    with owner.app.state.receiver.store.transaction() as conn:
        row = conn.execute("SELECT state FROM sequential_runs WHERE id=?", (run_id,)).fetchone()
        state = json.loads(row["state"])
        if stored_version is None:
            del state["prompt_version"]
        else:
            state["prompt_version"] = stored_version
        conn.execute("UPDATE sequential_runs SET state=? WHERE id=?", (json.dumps(state), run_id))

    claims = owner.post(PATH, json=form).json()
    assert claims["prompt_version"] == sequential_api.LEGACY_PROMPT_VERSION
    calls = mock_provider(monkeypatch, completion('{"bid":null}'))
    reply = owner.post(f"{PATH}/{run_id}/advance", json={"expected_round": 9, "api_key": SECRET})
    assert reply.status_code == 200
    assert calls[0]["messages"][0]["content"] == (
        "You are the focal bidder. Choose one action for the current round based on "
        "your observation. Return exactly one JSON object with one field named bid. "
        "Its value must be an integer from zero to your remaining balance inclusive, "
        "or null to abstain."
    )
    assert reply.json()["prompt_version"] == claims["prompt_version"]


def test_fixed_origin_and_matched_prompts(monkeypatch):
    calls = mock_provider(monkeypatch, completion('{"bid":65}'))
    observations = [
        sequential.observe(sequential.start("deepseek", chance, seed, True))
        for chance, seed in ((80, 0), (80, 98765), (40, 98765))
    ]
    for obs in observations:
        assert sequential_api.call_deepseek(obs, SECRET) == 65
    first, matched, counterfactual = calls
    assert first == matched
    assert first["thinking"] == {"type": "disabled"} and first["temperature"] == 0
    assert first["model"] == "deepseek-flash" and first["response_format"] == {
        "type": "json_object"
    }
    assert first["messages"][0] == counterfactual["messages"][0]
    public = json.loads(first["messages"][1]["content"])
    other = json.loads(counterfactual["messages"][1]["content"])
    assert "70 credits with a 80% chance" in public["forecast"][-1]
    assert "70 credits with a 40% chance" in other["forecast"][-1]
    assert public["forecast"].pop() != other["forecast"].pop()
    assert public == other
    assert not ({"seed", "pacing_lambda", "chance", "policy"} & public.keys())
    assert SECRET not in json.dumps(first)


@pytest.mark.parametrize("raw,status", [
    (completion('{"bid":true}'), 200), (completion('{"bid":2.0}'), 200),
    (completion('{"bid":101}'), 200), (completion('{"bid":1,"bid":2}'), 200),
    (completion('{"bid":20,"reason":"private"}'), 200), (completion('{"bid":2}', "length"), 200),
    (b"bad-json", 200), (b"x" * 70_000, 200), (SECRET.encode(), 307), (SECRET.encode(), 401),
])
def test_failed_provider_payload_does_not_leak_or_redirect(monkeypatch, raw, status):
    calls = mock_provider(monkeypatch, raw, status)
    obs = sequential.observe(sequential.start("deepseek", 80, 42, True))
    with pytest.raises(ValueError) as error:
        sequential_api.call_deepseek(obs, SECRET)
    assert SECRET not in str(error.value) and len(calls) == 1
