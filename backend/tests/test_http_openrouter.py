"""Follow a Markdown seat through the HTTP API, replacing only the provider connection."""

import json
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.auction_sim.main import create_app


def test_openrouter_bid_replays_after_restart_without_a_key(tmp_path):
    database = tmp_path / "lab.sqlite3"
    app = create_app(database)
    credentials = {"username": "researcher", "password": "local-test-password"}
    key = "sk-or-v1-" + "0" * 64
    model = "openai/gpt-4o-mini"
    with TestClient(app) as client:
        app.state.auth.create_admin(**credentials)
        login = client.post("/api/auth/login", json=credentials)
        client.headers["X-CSRF-Token"] = login.json()["csrf_token"]
        starter, = client.get("/api/lab/strategies").json()["strategies"]
        config = {
            "item_name": "Slot", "llm_provider": "openrouter", "llm_model": model,
            "max_llm_calls": 1,
            "bidders": [
                {"id": "a", "name": "A", "valuation": 90, "budget": 100, "agent_id": starter["id"]},
                {"id": "b", "name": "B", "valuation": 40, "budget": 100},
            ],
        }
        for settings in [
            {"llm_provider": "openai", "llm_model": model},
            {"llm_provider": "openrouter", "llm_model": "gpt-4o-mini"},
            {"llm_provider": "openrouter", "llm_model": "openai//gpt-4o-mini"},
        ]:
            assert client.post("/api/runs", json={**config, **settings}).status_code == 422
        run = client.post("/api/runs", json=config)
        assert run.status_code == 201, run.text
        path = f"/api/runs/{run.json()['id']}"
        assert client.post(path + "/advance").json()["next_actor"] == "a"

        with patch("backend.auction_sim.external_agents.http.client.HTTPSConnection") as connect:
            rejected = client.post(path + "/advance", json={"api_key": "sk-test-openai-only"})
            assert rejected.status_code == 422
            assert "OpenRouter" in rejected.text
            assert client.get(path + "/agent-attempts").json()["calls_used"] == 0
            connect.assert_not_called()

            response = connect.return_value.getresponse.return_value
            response.status = 200
            response.read.return_value = json.dumps({
                "status": "completed", "output": [{"type": "message", "content": [
                    {"type": "output_text", "text": json.dumps({
                        "decision": {"type": "bid", "payload": {"amount": 70}},
                        "summary": "The price fits my budget.",
                    })},
                ]}],
            }).encode()
            settled = client.post(path + "/execute", json={"api_key": key})
            assert settled.status_code == 200, settled.text
            assert settled.json()["results"]["revenue"] == 70
            assert connect.call_count == 1 and connect.call_args.args[0] == "openrouter.ai"
            request = connect.return_value.request.call_args
            assert request.args[:2] == ("POST", "/api/v1/responses")
            assert json.loads(request.kwargs["body"])["model"] == model
            assert request.kwargs["headers"]["Authorization"] == f"Bearer {key}"
        session = client.cookies

    with TestClient(create_app(database)) as restarted:
        restarted.cookies.update(session)
        replay = restarted.get(path + "/replay").json()
        assert replay == settled.json()
        assert (replay["llm_provider"], replay["llm_model"]) == ("openrouter", model)
        assert restarted.get(path + "/agent-attempts").json()["calls_used"] == 1
        audit = restarted.get(path + "/export")
        assert audit.status_code == 200
        assert key not in audit.text
