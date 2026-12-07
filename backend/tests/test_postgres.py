"""Real PostgreSQL integration tests, isolated from existing tables by schema.

Set AUCTION_TEST_DATABASE_URL to a PostgreSQL test connection with permission to
create schemas. Every test creates and removes only its own randomly named schema.
"""

import os
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from backend.auction_sim.lab import STARTER_NAME, STARTER_SOURCE
from backend.auction_sim.main import create_app
from backend.auction_sim.models import RunConfig
from backend.auction_sim.receiver import Receiver
from backend.auction_sim.storage import Store

PASSWORD = "Postgres-Test-42!"


@pytest.fixture
def postgres_url():
    configured = os.environ.get("AUCTION_TEST_DATABASE_URL")
    if not configured:
        pytest.skip("Set AUCTION_TEST_DATABASE_URL to run PostgreSQL integration tests")
    base = make_url(configured)
    if base.get_backend_name() not in ("postgresql", "postgres"):
        pytest.fail("AUCTION_TEST_DATABASE_URL must point to PostgreSQL")
    base = base.set(drivername="postgresql+psycopg")
    schema = f"han2601_test_{uuid4().hex}"
    engine = create_engine(base, pool_pre_ping=True)
    with engine.begin() as connection:
        connection.execute(CreateSchema(schema))
    options = str(base.query.get("options", ""))
    scoped = base.update_query_dict({"options": f"{options} -csearch_path={schema}".strip()})
    try:
        yield scoped.render_as_string(hide_password=False)
    finally:
        # SQLAlchemy quotes this exact, internally generated schema identifier.
        with engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        engine.dispose()


def authenticate(client, username):
    response = client.post(
        "/api/auth/login", json={"username": username, "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return response.json()["user"]


def config():
    return RunConfig(
        item_name="PostgreSQL integration item",
        reserve_price=0,
        bidders=[
            {"id": "alpha", "name": "Alpha", "valuation": 100, "budget": 100},
            {"id": "bravo", "name": "Bravo", "valuation": 120, "budget": 120},
            {"id": "charlie", "name": "Charlie", "valuation": 90, "budget": 90},
        ],
    )


def test_postgres_authentication_and_revocation_survive_restart(postgres_url):
    username = f"user-{uuid4().hex[:12]}"
    with TestClient(create_app(db_path=postgres_url)) as first:
        first.app.state.auth.create_admin(username, PASSWORD)
        user = authenticate(first, username)
        original_cookies = dict(first.cookies)
        csrf = first.headers["X-CSRF-Token"]
        assert user["role"] == "admin"
    with TestClient(create_app(db_path=postgres_url)) as second:
        second.cookies.update(original_cookies)
        second.headers["X-CSRF-Token"] = csrf
        response = second.get("/api/auth/me")
        assert response.status_code == 200
        assert response.json()["user"] == user
        assert second.post("/api/auth/logout").status_code in (200, 204)
    with TestClient(create_app(db_path=postgres_url)) as third:
        third.cookies.update(original_cookies)
        assert third.get("/api/auth/me").status_code == 401
        assert authenticate(third, username) == user


def test_postgres_lab_session_reads_complete_experiment_audit(postgres_url):
    app = create_app(db_path=postgres_url)
    with TestClient(app) as admin:
        app.state.auth.create_admin("postgres-admin", PASSWORD)
        authenticate(admin, "postgres-admin")
        created = admin.post("/api/runs", json=config().model_dump(exclude_none=True))
        assert created.status_code == 201, created.text
        path = f"/api/runs/{created.json()['id']}"
        result = admin.post(f"{path}/execute").json()
        assert result["bids"] == {"alpha": 80, "bravo": 96, "charlie": 72}
        assert result["results"]["revenue"] == 96
        assert result == admin.get(f"{path}/replay").json()
        audit = admin.get(f"{path}/export").json()
        assert audit["run"] == result
        assert audit["events"] == admin.get(f"{path}/events").json()["events"]


def test_postgres_concurrent_workers_serialize_each_transition_once(postgres_url):
    first_store = Store(postgres_url)
    second_store = Store(postgres_url)
    try:
        first_store.initialize()
        receivers = (Receiver(first_store), Receiver(second_store))
        run = receivers[0].create(config())

        def step(index):
            return receivers[index % 2].advance(run["id"])

        with ThreadPoolExecutor(max_workers=6) as executor:
            results = list(executor.map(step, range(18)))
        assert results
        completed = receivers[0].get(run["id"])
        assert completed["status"] == "settled"
        assert completed["results"]["winner_id"] == "bravo"
        assert completed["results"]["revenue"] == 96
        events = receivers[0].events(run["id"])
        assert [event["seq"] for event in events] == list(range(1, 8))
        assert sum(event["type"] == "auction_settled" for event in events) == 1
        assert sum(event["type"] == "bid_submitted" for event in events) == 3
        assert receivers[1].replay(run["id"])["results"] == completed["results"]
    finally:
        first_store.close()
        second_store.close()


def test_postgres_concurrent_experiments_have_distinct_permanent_numbers(postgres_url):
    store = Store(postgres_url)
    store.initialize()
    try:
        receiver = Receiver(store)
        form = config().model_copy(update={"item_name": "item"})
        with ThreadPoolExecutor(max_workers=4) as pool:
            runs = list(pool.map(lambda _: receiver.create(form), range(4)))
        expected = {f"experiment {n}" for n in range(1, 5)}
        assert {run["experiment_name"] for run in runs} == expected
        store.initialize()
        for run in runs:
            assert receiver.get(run["id"]) == receiver.replay(run["id"]) == run
    finally:
        store.close()


def test_postgres_partial_v0_run_persists_and_replays_exactly(postgres_url):
    first_store = Store(postgres_url)
    first_store.initialize()
    first = Receiver(first_store)
    run = first.create(config())
    first.advance(run["id"])
    partial = first.advance(run["id"])
    first_store.close()
    second_store = Store(postgres_url)
    try:
        second_store.initialize()
        second = Receiver(second_store)
        assert second.get(run["id"]) == partial
        completed = second.execute(run["id"])
        assert second.replay(run["id"], through=partial["event_count"]) == partial
        assert second.replay(run["id"]) == completed
        assert completed["results"]["revenue"] == 96
    finally:
        second_store.close()


def test_postgres_concurrent_uploads_pin_one_python_version(postgres_url):
    app = create_app(db_path=postgres_url)
    with TestClient(app) as client:
        app.state.auth.create_admin("lab-researcher", PASSWORD)
        authenticate(client, "lab-researcher")
        form = {
            "kind": "python", "name": "valuation",
            "source": ('class Strategy:\n    def act(self, observation):\n'
                       '        return {"type":"bid","payload":{"amount":77}}'),
        }
        with ThreadPoolExecutor(max_workers=2) as pool:
            duplicates = list(pool.map(
                lambda _: client.post("/api/lab/strategies", json=form), range(2),
            ))
        assert all(reply.status_code == 201 for reply in duplicates)
        asset = duplicates[0].json()
        assert duplicates[1].json() == asset
        spec = config().model_dump(exclude_none=True)
        spec["bidders"][0]["agent_id"] = asset["id"]
        run = client.post("/api/runs", json=spec)
        assert run.status_code == 201, run.text
        path = f"/api/runs/{run.json()['id']}"
        settled = client.post(f"{path}/execute")
        assert settled.status_code == 200, settled.text
        assert settled.json()["bids"]["alpha"] == 77
        audit = client.get(f"{path}/export").json()
        assert [(r["status"], r["agent_id"]) for r in audit["agent_attempts"]] == [
            ("accepted", asset["id"])
        ]


def test_postgres_concurrent_first_uploads_preserve_starter_version(postgres_url):
    path = "/api/lab/strategies"
    with (
        TestClient(create_app(db_path=postgres_url)) as first,
        TestClient(create_app(db_path=postgres_url)) as second,
    ):
        first.app.state.auth.create_admin("markdown-owner", PASSWORD)
        for client in (first, second):
            authenticate(client, "markdown-owner")
        start = Barrier(2)

        def upload(client, source):
            start.wait(timeout=10)
            response = client.post(path, json={
                "name": STARTER_NAME, "kind": "markdown", "source": source,
            })
            assert response.status_code == 201, response.text
            return response.json()

        sources = ("Bid half your valuation.", "Bid your full valuation.")
        with ThreadPoolExecutor(max_workers=2) as pool:
            uploads = list(pool.map(upload, (first, second), sources))
        assert sorted(asset["version"] for asset in uploads) == [2, 3]

        library = first.get(path).json()["strategies"]
        assert second.get(path).json()["strategies"] == library
        assert sorted(asset["version"] for asset in library) == [1, 2, 3]
        starter = next(asset for asset in library if asset["version"] == 1)
        assert (starter["name"], starter["kind"]) == (STARTER_NAME, "markdown")
        for asset, source in [(starter, STARTER_SOURCE), *zip(uploads, sources)]:
            assert asset in library
            stored = second.get(f"{path}/{asset['id']}/source")
            assert stored.status_code == 200, stored.text
            assert stored.json() == {**asset, "source": source}
