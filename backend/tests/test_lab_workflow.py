"""Owner-scoped uploads, durable external turns and retries via the experiment API."""

import hashlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from backend.auction_sim.lab import STARTER_NAME, STARTER_SOURCE
from backend.auction_sim.main import create_app

PROGRAM = """class Strategy:
    def act(self, observation):
        return {"type": "bid", "payload": {"amount": observation["valuation"] - 10},
                "summary": "Bid ten credits below my valuation."}
"""


@pytest.fixture
def lab_clients(tmp_path):
    app = create_app(tmp_path / "lab.sqlite3")
    with ExitStack() as stack:
        clients = {}
        for name in ("owner", "peer"):
            client = stack.enter_context(TestClient(app))
            password = "only-for-local-test"
            app.state.auth.create_admin(name, password)
            auth = client.post("/api/auth/login", json={"username": name, "password": password})
            client.headers["X-CSRF-Token"] = auth.json()["csrf_token"]
            clients[name] = client
        clients["anonymous"] = stack.enter_context(TestClient(app))
        yield clients


def upload(client, kind, source, name="Focal"):
    response = client.post("/api/lab/strategies", json={"name": name, "kind": kind,
                                                        "source": source})
    assert response.status_code == 201, response.text
    return response.json()


def config(agent_id, **options):
    return {"bidders": [{"id": "a", "name": "A", "valuation": 100, "budget": 100,
                         "agent_id": agent_id},
                        {"id": "b", "name": "B", "valuation": 60, "budget": 80}],
            "item_name": "Trial", **options}


def test_uploaded_python_is_private_and_run_pins_original_version(lab_clients):
    owner, peer, anonymous = (lab_clients[n] for n in ("owner", "peer", "anonymous"))
    v1 = upload(owner, "python", PROGRAM)
    assert upload(owner, "python", PROGRAM) == v1
    assert upload(owner, "python", PROGRAM.replace(" - 10", " - 20"))["version"] == 2
    assert "source" not in owner.get("/api/lab/strategies").text
    peer_library = peer.get("/api/lab/strategies").json()["strategies"]
    assert [(a["name"], a["kind"]) for a in peer_library] == [(STARTER_NAME, "markdown")]
    assert anonymous.get("/api/lab/strategies").status_code == 401
    assert peer.post("/api/runs", json=config(v1["id"])).status_code == 422
    invalid_config = config(v1["id"], llm_provider="openrouter")
    assert owner.post("/api/runs", json=invalid_config).status_code == 422
    run = owner.post("/api/runs", json=config(v1["id"]))
    assert run.status_code == 201, run.text
    path = f"/api/runs/{run.json()['id']}"
    assert peer.get(path).status_code == 404
    assert peer.get(path + "/agent-attempts").status_code == 404
    assert anonymous.get(path + "/agent-attempts").status_code == 401
    settled = owner.post(path + "/execute")
    assert settled.status_code == 200, settled.text
    assert settled.json()["results"]["revenue"] == 90
    assert settled.json()["bidders"][0]["agent_sha256"] == v1["sha256"]
    assert owner.get(path + "/replay").json() == settled.json()
    audit = owner.get(path + "/export").json()
    assert [r["status"] for r in audit["agent_attempts"]] == ["accepted"]
    notes = [e["decision_note"] for e in audit["events"] if "decision_note" in e]
    assert notes == [
        {"source": "python", "text": "Bid ten credits below my valuation."},
        {"source": "rule", "text": "80% of valuation 60, rounded down, is 48."},
    ]
    assert owner.get(path + "/events").json()["events"] == audit["events"]
    assert peer.get(path + "/events").status_code == 404
    summary = owner.get(path + "/agent-attempts").json()
    assert summary["total"] == 1 and summary["calls_used"] == 0
    assert summary["model"] is None and summary["calls_remaining"] is None


def test_markdown_claim_releases_lock_and_prevents_duplicate_calls(lab_clients, monkeypatch):
    owner = lab_clients["owner"]
    asset = upload(owner, "markdown", "Use your valuation.")
    run = owner.post("/api/runs", json=config(asset["id"], max_llm_calls=1)).json()
    path = f"/api/runs/{run['id']}"
    opened = owner.post(path + "/advance").json()
    entered, release = Event(), Event()
    called = []
    secret = "test-key-not-valid"
    options = {"api_key": secret, "expected_event_count": opened["event_count"]}

    def fake_adapter(kind, source, observation, *, api_key, model, provider, usage):
        called.append(kind)
        assert api_key == secret and model == run["llm_model"] and provider == "openai"
        entered.set()
        assert release.wait(5)
        usage.update(input_tokens=99, output_tokens=10)
        return {"type": "bid", "payload": {"amount": 83}, "summary": "I discounted my bid."}

    monkeypatch.setattr("backend.auction_sim.receiver.run_external", fake_adapter)
    with ThreadPoolExecutor() as pool:
        result = pool.submit(owner.post, path + "/advance", json=options)
        try:
            assert entered.wait(5)
            pending = owner.get(path + "/agent-attempts").json()
            assert pending["attempts"][0]["status"] == "running"
            assert pending["calls_used"] == 1 and pending["calls_remaining"] == 0
            # A second writer can acquire a DB transaction while the model is waiting.
            assert owner.post(path + "/advance", json=options).status_code == 409
        finally:
            release.set()
        assert result.result().status_code == 200
    assert owner.post(path + "/advance", json=options).status_code == 409
    assert owner.post(path + "/execute").json()["results"]["revenue"] == 83
    assert owner.get(path + "/replay").json()["results"]["revenue"] == 83
    audit = owner.get(path + "/export")
    assert secret not in audit.text
    assert audit.json()["agent_attempts"][0]["input_tokens"] == 99
    event = next(e for e in audit.json()["events"] if e["actor"] == "a")
    assert event["decision_note"] == {"source": "model", "text": "I discounted my bid."}
    assert called == ["markdown"]
    history = owner.get(path + "/agent-attempts")
    assert history.json()["attempts"][0]["status"] == "accepted"
    assert secret not in history.text and "Use your valuation." not in history.text


def test_invalid_external_decision_is_audited_and_same_bidder_can_retry(lab_clients, monkeypatch):
    owner = lab_clients["owner"]
    asset = upload(owner, "markdown", "Bid.")
    run = owner.post("/api/runs", json=config(asset["id"], max_llm_calls=2)).json()
    path = f"/api/runs/{run['id']}"
    owner.post(path + "/advance")
    assert owner.post(path + "/advance").status_code == 422
    options = {"api_key": "unit-test-key"}
    bids = iter([1000, 72])
    monkeypatch.setattr("backend.auction_sim.receiver.run_external", lambda *a, **kw: {
        "type": "bid", "payload": {"amount": next(bids)}
    })
    assert owner.post(path + "/advance", json=options).status_code == 422
    assert owner.get(path).json()["next_actor"] == "a"
    assert owner.post(path + "/execute", json=options).status_code == 200
    attempts = owner.get(path + "/export").json()["agent_attempts"]
    assert [r["status"] for r in attempts] == ["invalid", "accepted"]


def test_refusals_visible_before_settlement_and_history_is_bounded(lab_clients, monkeypatch):
    owner = lab_clients["owner"]
    asset = upload(owner, "markdown", "Private agent instructions.")
    run = owner.post("/api/runs", json=config(asset["id"], max_llm_calls=21)).json()
    path = f"/api/runs/{run['id']}"
    owner.post(path + "/advance")

    def provider(*args, **kwargs):
        return {"status": "completed", "output": [{"type": "message", "content": [
            {"type": "refusal", "refusal": "Private model text."}]}],
            "usage": {"input_tokens": 90, "output_tokens": 0}}

    monkeypatch.setattr("backend.auction_sim.external_agents._provider_response", provider)
    for _ in range(21):
        assert owner.post(path + "/advance", json={"api_key": "test-key"}).status_code == 422
    assert owner.get(path).json()["status"] == "collecting"
    result = owner.get(path + "/agent-attempts")
    assert result.status_code == 200
    history = result.json()
    assert history["model"] == run["llm_model"]
    assert (history["total"], history["calls_used"], history["max_calls"]) == (21, 21, 21)
    assert history["calls_remaining"] == 0 and len(history["attempts"]) == 20
    assert {row["status"] for row in history["attempts"]} == {"refused"}
    assert {row["input_tokens"] for row in history["attempts"]} == {90}
    for private in ("Private model text.", "Private agent instructions.", "test-key"):
        assert private not in result.text


def test_failed_provider_call_counts_toward_pinned_budget(lab_clients, monkeypatch):
    owner = lab_clients["owner"]
    asset = upload(owner, "markdown", "Bid.")
    run = owner.post("/api/runs", json=config(asset["id"], max_llm_calls=1)).json()
    path = f"/api/runs/{run['id']}"
    owner.post(path + "/advance")
    calls = []

    def offline(*args, **kwargs):
        calls.append(True)
        raise ValueError("OpenAI connection failed or timed out")

    monkeypatch.setattr("backend.auction_sim.receiver.run_external", offline)
    for expected in ("timed out", "call limit"):
        response = owner.post(path + "/advance", json={"api_key": "unit-test-key"})
        assert response.status_code == 422 and expected in response.text
    assert len(calls) == 1
    assert owner.get(path).json()["next_actor"] == "a"


def test_library_starts_with_one_agent_markdown_and_shows_sources_to_the_owner(lab_clients):
    owner, peer, anonymous = (lab_clients[n] for n in ("owner", "peer", "anonymous"))
    first = owner.get("/api/lab/strategies").json()["strategies"]
    assert owner.get("/api/lab/strategies").json()["strategies"] == first
    (starter,) = first
    assert (starter["name"], starter["kind"], starter["version"]) == (STARTER_NAME, "markdown", 1)

    source = owner.get(f"/api/lab/strategies/{starter['id']}/source")
    assert source.status_code == 200
    assert source.json() == {**starter, "source": STARTER_SOURCE}
    assert peer.get(f"/api/lab/strategies/{starter['id']}/source").status_code == 404
    assert anonymous.get(f"/api/lab/strategies/{starter['id']}/source").status_code == 401

    v1 = upload(owner, "python", PROGRAM)
    assert owner.get(f"/api/lab/strategies/{v1['id']}/source").json()["source"] == PROGRAM
    assert peer.get(f"/api/lab/strategies/{v1['id']}/source").status_code == 404

    # Uploading under the built-in name adds a version instead of a second starter.
    response = owner.post("/api/lab/strategies", json={
        "name": STARTER_NAME, "kind": "markdown", "source": "# Revised bidder\n"})
    assert response.json()["version"] == 2
    library = owner.get("/api/lab/strategies").json()["strategies"]
    names = [(a["name"], a["version"]) for a in library]
    assert names.count((STARTER_NAME, 1)) == 1 and (STARTER_NAME, 2) in names


@pytest.mark.parametrize("source, version", [(STARTER_SOURCE, 1), ("My own bidder.\n", 2)])
def test_first_upload_under_starter_name_seeds_official_version(lab_clients, source, version):
    owner = lab_clients["owner"]
    asset = upload(owner, "markdown", source, name=STARTER_NAME)
    assert asset["version"] == version
    assert upload(owner, "markdown", source, name=STARTER_NAME) == asset
    library = owner.get("/api/lab/strategies").json()["strategies"]
    assert [(a["name"], a["version"]) for a in library] == [
        (STARTER_NAME, v) for v in range(version, 0, -1)
    ]
    starter = owner.get(f"/api/lab/strategies/{library[-1]['id']}/source").json()
    assert starter["source"] == STARTER_SOURCE
    with TestClient(create_app(owner.app.state.receiver.store.path)) as restarted:
        restarted.cookies.update(owner.cookies)
        assert restarted.get("/api/lab/strategies").json()["strategies"] == library


def test_legacy_name_collision_preserves_pinned_versions_and_replay(lab_clients, monkeypatch):
    owner = lab_clients["owner"]
    store = owner.app.state.receiver.store
    owner_id = owner.get("/api/auth/me").json()["user"]["id"]
    # Rows written before the starter existed, including a user-chosen fallback name.
    legacy_ids = []
    with store.transaction() as conn:
        for name, version, source in [
            (STARTER_NAME, 1, "Bid one credit."),
            (STARTER_NAME, 2, "Bid two credits."),
            (f"{STARTER_NAME} (built-in)", 1, "My other bidder."),
        ]:
            asset_id = uuid4().hex
            digest = hashlib.sha256(source.encode()).hexdigest()
            conn.execute(
                "INSERT INTO lab_strategies (id,owner_id,name,version,kind,source,sha256,"
                "created_at) VALUES (?,?,?,?,'markdown',?,?,?)",
                (asset_id, owner_id, name, version, source, digest, "2025-01-01T00:00:00+00:00"),
            )
            legacy_ids.append(asset_id)
    legacy = [owner.get(f"/api/lab/strategies/{i}/source").json() for i in legacy_ids]
    config_with_both = config(legacy_ids[0])
    config_with_both["bidders"][1]["agent_id"] = legacy_ids[1]
    run = owner.post("/api/runs", json=config_with_both)
    assert run.status_code == 201, run.text
    path = f"/api/runs/{run.json()['id']}"
    bids_by_source = {item["source"]: item["version"] for item in legacy[:2]}

    def bid(kind, source, *args, **kwargs):
        return {"type": "bid", "payload": {"amount": bids_by_source[source]}}

    monkeypatch.setattr("backend.auction_sim.receiver.run_external", bid)
    options = {"api_key": "unit-test-key"}
    owner.post(path + "/advance")
    partial = owner.post(path + "/advance", json=options).json()
    assert partial["bids"] == {"a": 1}

    library = owner.get("/api/lab/strategies").json()["strategies"]
    (starter,) = [item for item in library if item["id"] not in legacy_ids]
    assert (starter["name"], starter["version"]) == (f"{STARTER_NAME} (built-in 2)", 1)
    source = owner.get(f"/api/lab/strategies/{starter['id']}/source").json()
    assert source["source"] == STARTER_SOURCE
    assert len(library) == len(legacy) + 1
    for item in legacy:
        assert owner.get(f"/api/lab/strategies/{item['id']}/source").json() == item
    latest = upload(owner, "markdown", legacy[1]["source"], name=STARTER_NAME)
    assert latest["id"] == legacy_ids[1]

    with TestClient(create_app(store.path)) as restarted:
        restarted.cookies.update(owner.cookies)
        restarted.headers["X-CSRF-Token"] = owner.headers["X-CSRF-Token"]
        assert restarted.get("/api/lab/strategies").json()["strategies"] == library
        assert restarted.get(path).json() == restarted.get(path + "/replay").json() == partial
        settled = restarted.post(path + "/execute", json=options).json()
        assert settled["bids"] == {"a": 1, "b": 2}
        assert restarted.get(path + "/replay").json() == settled
