"""A fresh login can reopen a whole comparison without rerunning a bidder."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient

from backend.auction_sim import comparison
from backend.auction_sim.main import create_app
from backend.tests.test_comparison import strategy
from backend.tests.test_postgres import postgres_url as postgres_url

GROUPS = "/api/lab/comparisons"
CAMPAIGNS = "/api/lab/sequential/runs"
TRIALS = "/api/lab/comparison/trials"
PASSWORD = "group-restore-test"


def login(client, name):
    auth = client.post("/api/auth/login", json={"username": name, "password": PASSWORD})
    assert auth.status_code == 200
    client.headers["X-CSRF-Token"] = auth.json()["csrf_token"]


def group_plan():
    return {
        "id": str(uuid4()), "kind": "sequential", "seed": 137, "checkpoint": True,
        "arms": [
            {"policy": policy, "chance": 40, "request_id": str(uuid4())}
            for policy in ("fixed_80", "dp", "pacing")
        ],
    }


def campaign_body(plan, i):
    return {**plan["arms"][i], "seed": plan["seed"], "checkpoint": plan["checkpoint"]}


def exercise_group_recovery(database):
    app = create_app(database)
    with TestClient(app) as client:
        for name in ("researcher", "colleague"):
            app.state.auth.create_admin(name, PASSWORD)
        login(client, "researcher")
        plan = group_plan()
        # Existing runs from the tab-scoped implementation may already be underway.
        first = client.post(CAMPAIGNS, json=campaign_body(plan, 0)).json()
        latest = client.post(f"{CAMPAIGNS}/{first['id']}/advance", json={"expected_round": 9})
        assert latest.status_code == 200
        created = client.post(GROUPS, json=plan)
        assert created.status_code == 201, created.text
        initial = created.json()
        assert initial["runs"] == [latest.json()]
        assert [a.get("id") for a in initial["arms"]] == [first["id"], None, None]
        retry = client.post(GROUPS, json=plan)
        assert retry.json() == initial
        rejected = client.post(GROUPS, json={**plan, "id": str(uuid4()), "checkpoint": False})
        assert rejected.status_code == 409
        # Changed designs cannot take an unstarted slot.
        assert client.post(CAMPAIGNS, json={**campaign_body(plan, 1), "seed": 0}).status_code == 409
        second = client.post(CAMPAIGNS, json=campaign_body(plan, 1)).json()
    with TestClient(create_app(database)) as revived:
        login(revived, "researcher")
        listing = revived.get(GROUPS, params={"kind": "sequential"}).json()["groups"]
        assert [(row["id"], row["total"]) for row in listing] == [(plan["id"], 3)]
        restored = revived.get(f"{GROUPS}/{plan['id']}").json()
        assert restored["runs"] == [latest.json(), second]
        assert len(restored["arms"]) == 3
        # A different account, even with admin role, cannot access the plan.
        login(revived, "colleague")
        assert revived.get(f"{GROUPS}/{plan['id']}").status_code == 404
        assert revived.get(GROUPS, params={"kind": "sequential"}).json() == {"groups": []}
        other = revived.post(GROUPS, json=plan)
        assert other.status_code == 201 and other.json()["runs"] == []


def test_comparisons_survive_sqlite_restart(tmp_path):
    exercise_group_recovery(tmp_path / "lab.sqlite3")


def test_comparisons_survive_postgres_restart(postgres_url):
    exercise_group_recovery(postgres_url)


def test_resumed_sealed_group_keeps_the_original_item_for_every_strategy(tmp_path, monkeypatch):
    database = tmp_path / "paired.sqlite3"
    app = create_app(database)
    with TestClient(app) as client:
        app.state.auth.create_admin("researcher", PASSWORD)
        login(client, "researcher")
        asset = strategy(client, "python", "sealed_strategy.py")
        plan = {"id": str(uuid4()), "kind": "sealed", "seed": 42, "count": 1,
                "mechanism": "second_price_sealed_bid", "agent_ids": [asset]}
        first, second = client.post(GROUPS, json=plan).json()["slots"]
        inputs = {"seed": plan["seed"], "mechanism": plan["mechanism"]}
        current_config = comparison.trial_config

        def legacy_config(trial, markdown):
            config = current_config(trial, markdown)
            return config.model_copy(update={"item_name": "GPU time allocation"})

        with monkeypatch.context() as previous_version:
            previous_version.setattr(comparison, "trial_config", legacy_config)
            baseline = client.post(TRIALS, json={**first, **inputs}).json()
            assert baseline["completed"]

    with TestClient(create_app(database)) as reopened:
        login(reopened, "researcher")
        challenger = reopened.post(TRIALS, json={**second, **inputs}).json()
        assert challenger["completed"]
        for row in (baseline, challenger):
            replay = reopened.get(f"/api/runs/{row['run_id']}/replay").json()
            assert replay["item_name"] == "GPU time allocation"


def test_recover_scored_and_failed_sealed_slots(tmp_path, monkeypatch):
    path = tmp_path / "lab.sqlite3"
    app = create_app(path)
    with TestClient(app) as client:
        app.state.auth.create_admin("researcher", PASSWORD)
        app.state.auth.create_admin("colleague", PASSWORD)
        login(client, "researcher")
        asset = strategy(client, "markdown", "Agent.md")
        plan = {"id": str(uuid4()), "kind": "sealed", "seed": 42, "count": 1,
                "mechanism": "second_price_sealed_bid", "agent_ids": [asset],
                "provider": "openrouter", "model": "openai/gpt-4o-mini"}
        created = client.post(GROUPS, json=plan).json()
        assert created["arms"][0]["label"] == "Fixed 80%"
        assert created["arms"][1]["markdown"] and created["rows"] == []
        assert created["provider"] == "openrouter"
        assert client.post(GROUPS, json={**plan, "count": 2}).status_code == 409
        assert client.post(GROUPS, json={**plan, "provider": "openai"}).status_code == 422
        openai_settings = {"provider": "openai", "model": "gpt-4o-mini"}
        assert client.post(GROUPS, json={**plan, **openai_settings}).status_code == 409
        assert client.post(GROUPS, json={**plan, "api_key": "forbidden"}).status_code == 422
        first, last = created["slots"]
        inputs = {"seed": plan["seed"], "mechanism": plan["mechanism"]}
        malformed = client.post(TRIALS, json={**first, **inputs, "scenario_index": 1})
        assert malformed.status_code == 409
        baseline_with_provider = {**first, **inputs, "provider": "openrouter"}
        assert client.post(TRIALS, json=baseline_with_provider).status_code == 422
        py_asset = strategy(client, "python", "sealed_strategy.py")
        assert client.post(GROUPS, json={**plan, "agent_ids": [py_asset]}).status_code == 422

        def failure(*args, **kwargs):
            assert kwargs["provider"] == "openrouter" and kwargs["model"] == plan["model"]
            raise ValueError("OpenRouter quota or rate limit reached")

        monkeypatch.setattr("backend.auction_sim.receiver.run_external", failure)
        success = client.post(TRIALS, json={**first, **inputs})
        failed_form = {**last, **inputs, "model": plan["model"], "provider": "openrouter",
                       "api_key": "sk-or-v1-unused-test-secret"}
        different = {**failed_form, **openai_settings, "api_key": "unused-test-secret"}
        assert client.post(TRIALS, json=different).status_code == 409
        assert client.post(TRIALS, json={**failed_form, "api_key": "wrong-key"}).status_code == 422
        failed = client.post(TRIALS, json=failed_form)
        assert success.json()["completed"] and not failed.json()["completed"]
        assert success.json()["provider"] is None and failed.json()["provider"] == "openrouter"
        assert "quota" in failed.json()["error"]
        assert client.post(TRIALS, json=failed_form).json() == failed.json()
        expected = [success.json(), failed.json()]
    with TestClient(create_app(path)) as fresh:
        login(fresh, "researcher")
        detail = fresh.get(f"{GROUPS}/{plan['id']}")
        assert detail.json()["rows"] == expected
        assert "unused-test-secret" not in detail.text
        assert fresh.get(GROUPS, params={"kind": "sealed"}).json()["groups"][0]["total"] == 2
        login(fresh, "colleague")
        assert fresh.get(f"{GROUPS}/{plan['id']}").status_code == 404
        for row in expected:
            run = "/api/runs/" + row["run_id"]
            assert fresh.get(run).status_code == 404
            assert fresh.get(run + "/replay").status_code == 404
    assert b"unused-test-secret" not in path.read_bytes()


def test_legacy_sealed_group_and_trial_retry_with_explicit_openai(tmp_path, monkeypatch):
    path = tmp_path / "legacy.sqlite3"
    app = create_app(path)
    calls = []

    def respond(*args, **kwargs):
        calls.append(kwargs["provider"])
        return {"type": "bid", "payload": {"amount": 10}}

    monkeypatch.setattr("backend.auction_sim.receiver.run_external", respond)
    with TestClient(app) as client:
        app.state.auth.create_admin("researcher", PASSWORD)
        login(client, "researcher")
        asset = strategy(client, "markdown", "Agent.md")
        plan = {"id": str(uuid4()), "kind": "sealed", "seed": 42, "count": 1,
                "mechanism": "first_price_sealed_bid", "agent_ids": [asset], "model": "model"}
        created = client.post(GROUPS, json=plan).json()
        slot = created["slots"][1]
        trial = {**slot, "seed": plan["seed"], "mechanism": plan["mechanism"],
                 "model": plan["model"], "api_key": "local-test-only"}
        result = client.post(TRIALS, json=trial).json()
        assert result["completed"] and calls == ["openai"]

        # Restore pre-provider JSON shapes, and verify both hashes using the original algorithm.
        with app.state.receiver.store.transaction() as conn:
            for table, column, fields in [
                ("comparison_groups", "request_digest", {k: v for k, v in plan.items()
                                                        if k != "id"}),
                ("comparison_members", "design_digest", {k: v for k, v in trial.items()
                                                        if k not in ("request_id", "api_key")}),
            ]:
                digest = hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
                assert conn.execute(f"SELECT 1 FROM {table} WHERE {column}=?", (digest,)).fetchone()
            conn.execute("UPDATE comparison_groups SET settings=json_remove(settings,'$.provider')")
            conn.execute("UPDATE runs SET state=json_remove(state,'$.llm_provider')")
            conn.execute("UPDATE events SET data=json_remove(data,'$.payload.config.llm_provider') "
                         "WHERE seq=1")

    with TestClient(create_app(path)) as fresh:
        login(fresh, "researcher")
        group = fresh.post(GROUPS, json={**plan, "provider": "openai"})
        assert group.status_code == 201 and group.json()["provider"] == "openai"
        assert group.json()["rows"] == [result]
        assert fresh.post(TRIALS, json={**trial, "provider": "openai"}).json() == result
        run = f"/api/runs/{result['run_id']}"
        assert fresh.get(run).json() == fresh.get(run + "/replay").json()
        assert fresh.get(run).json()["llm_provider"] == "openai"
        assert fresh.get(run + "/export").json()["agent_attempts"][0]["provider"] == "openai"
        assert calls == ["openai"]


def test_duplicate_post_from_two_tabs(tmp_path):
    path = tmp_path / "lab.sqlite3"
    app = create_app(path)
    with TestClient(app) as setup:
        app.state.auth.create_admin("researcher", PASSWORD)
        login(setup, "researcher")
        plan = group_plan()

        def submit(_):
            with TestClient(create_app(path)) as tab:
                login(tab, "researcher")
                resp = tab.post(GROUPS, json=plan)
                assert resp.status_code == 201, resp.text
                return resp.json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            left, right = list(pool.map(submit, range(2)))
        assert left == right
        assert len(setup.get(GROUPS, params={"kind": "sequential"}).json()["groups"]) == 1


def test_rejects_inconsistent_adoption_and_incomplete_or_duplicate_arms(tmp_path):
    app = create_app(tmp_path / "lab.sqlite3")
    with TestClient(app) as client:
        app.state.auth.create_admin("researcher", PASSWORD)
        login(client, "researcher")
        plan = group_plan()
        original = {**campaign_body(plan, 0), "seed": 100}
        assert client.post(CAMPAIGNS, json=original).status_code == 201
        assert client.post(GROUPS, json=plan).status_code == 409
        assert client.get(GROUPS, params={"kind": "sequential"}).json() == {"groups": []}
        for arms in (plan["arms"][:2], [plan["arms"][0]] * 3):
            assert client.post(GROUPS, json={**plan, "arms": arms}).status_code == 422
