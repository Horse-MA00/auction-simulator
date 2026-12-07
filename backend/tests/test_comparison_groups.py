"""A fresh login can reopen a whole comparison without rerunning a bidder."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

from fastapi.testclient import TestClient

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


def test_recover_scored_and_failed_sealed_slots(tmp_path, monkeypatch):
    path = tmp_path / "lab.sqlite3"
    app = create_app(path)
    with TestClient(app) as client:
        app.state.auth.create_admin("researcher", PASSWORD)
        app.state.auth.create_admin("colleague", PASSWORD)
        login(client, "researcher")
        asset = strategy(client, "markdown", "Agent.md")
        plan = {"id": str(uuid4()), "kind": "sealed", "seed": 42, "count": 1,
                "mechanism": "second_price_sealed_bid", "agent_ids": [asset], "model": "model"}
        created = client.post(GROUPS, json=plan).json()
        assert created["arms"][0]["label"] == "Fixed 80%"
        assert created["arms"][1]["markdown"] and created["rows"] == []
        assert client.post(GROUPS, json={**plan, "count": 2}).status_code == 409
        assert client.post(GROUPS, json={**plan, "api_key": "forbidden"}).status_code == 422
        first, last = created["slots"]
        inputs = {"seed": plan["seed"], "mechanism": plan["mechanism"]}
        malformed = client.post(TRIALS, json={**first, **inputs, "scenario_index": 1})
        assert malformed.status_code == 409

        def failure(*_args, **_kwargs):
            raise ValueError("OpenAI quota or rate limit reached")

        monkeypatch.setattr("backend.auction_sim.receiver.run_external", failure)
        success = client.post(TRIALS, json={**first, **inputs})
        failed_form = {**last, **inputs, "model": "model", "api_key": "unused-test-secret"}
        failed = client.post(TRIALS, json=failed_form)
        assert success.json()["completed"] and not failed.json()["completed"]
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
