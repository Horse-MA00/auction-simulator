"""External bidder adapters return the same action shape as an assigned human bidder."""

import json

import pytest

from backend.auction_sim import external_agents
from backend.auction_sim.agents import Observation
from backend.auction_sim.external_agents import run_external, validate_source

PROGRAM = """class Strategy:
    def act(self, observation):
        return {"type": "bid", "payload": {"amount": min(
            observation["valuation"] * 3 // 4, observation["budget"]
        )}}
"""


@pytest.fixture()
def observation():
    return Observation(
        "internal-run-id", 1, "collecting", "Book", 5, "alice", valuation=100, budget=70
    )


def test_uploaded_class_runs_in_real_worker(observation):
    validate_source("python", PROGRAM)
    assert run_external("python", PROGRAM, observation) == {
        "type": "bid",
        "payload": {"amount": 70},
    }


def test_upload_checks_class_including_its_definition(tmp_path):
    with pytest.raises(ValueError, match="Define class Strategy"):
        validate_source("python", "class Strategy:\n    pass")
    private_document = tmp_path / "host-only.txt"
    private_document.write_text("private document")
    with pytest.raises(ValueError, match="sandbox"):
        validate_source("python", f"open({str(private_document)!r}).read()\n" + PROGRAM)
    with pytest.raises(ValueError, match="32 KiB"):
        validate_source("markdown", "文" * (32 * 1024))


def test_sandbox_limits_and_bad_return_leave_adapter_usable(observation):
    infinite = "class Strategy:\n    def act(self, observation):\n        while True: pass"
    with pytest.raises(ValueError, match="sandbox"):
        run_external("python", infinite, observation)
    host_control = "class Strategy:\n    def act(self, obs): return {'type':'settle','payload':{}}"
    with pytest.raises(ValueError, match="unavailable"):
        run_external("python", host_control, observation)
    assert run_external("python", PROGRAM, observation)["payload"]["amount"] == 70


def mock_provider(monkeypatch, envelope, *, http_status=200):
    captured = {}

    class Connection:
        def __init__(self, host, timeout):
            captured.update(host=host, timeout=timeout)

        def request(self, method, path, body, headers):
            captured.update(method=method, path=path, body=json.loads(body), headers=headers)

        def getresponse(self):
            return self

        @property
        def status(self):
            return http_status

        def read(self, max_bytes):
            return json.dumps(envelope).encode()[:max_bytes]

        def close(self):
            captured["closed"] = True

    monkeypatch.setattr(external_agents.http.client, "HTTPSConnection", Connection)
    return captured


def call_provider(observation, usage=None):
    return run_external(
        "markdown",
        "Bid your valuation.",
        observation,
        api_key="private-test-key",
        model="test-model",
        usage=usage,
    )


def test_markdown_uses_structured_decisions_and_minimal_observation(monkeypatch, observation):
    decision = {"type": "bid", "payload": {"amount": 65}}
    envelope = {
        "status": "completed",
        "output": [
            {"type": "reasoning", "summary": [{"text": "ignored provider metadata"}]},
            {
                "type": "message",
                "content": [
                    {
                        "type": "output_text",
                        "text": json.dumps(
                            {"decision": decision, "summary": "I chose an affordable bid."}
                        ),
                    }
                ],
            },
        ],
        "usage": {"input_tokens": 90, "output_tokens": 11, "private": "not recorded"},
    }
    request = mock_provider(monkeypatch, envelope)
    usage = {}
    assert call_provider(observation, usage) == {
        **decision,
        "summary": "I chose an affordable bid.",
    }
    assert usage == {"input_tokens": 90, "output_tokens": 11}
    assert request["host"] == "api.openai.com"
    assert (request["method"], request["path"]) == ("POST", "/v1/responses")
    assert request["headers"]["Authorization"] == "Bearer private-test-key"
    body = request["body"]
    assert body["model"] == "test-model"
    assert body["store"] is False and body["text"]["format"]["strict"] is True
    assert "private-test-key" not in json.dumps(body)
    inputs = json.loads(body["input"])
    assert inputs["agent_instructions"] == "Bid your valuation."
    assert inputs["observation"]["budget"] == 70
    assert "session_id" not in inputs["observation"]
    assert "strategy" not in inputs["observation"]
    assert request["closed"]


@pytest.mark.parametrize(
    ("envelope", "expected"),
    [
        ({"status": "incomplete"}, "incomplete"),
        (
            {
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "content": [{"type": "refusal", "refusal": "private reason"}],
                    }
                ],
            },
            "declined",
        ),
        (
            {
                "status": "completed",
                "output": [
                    {"type": "message", "content": [{"type": "output_text", "text": "not-json"}]}
                ],
            },
            "invalid decision",
        ),
    ],
)
def test_provider_failures_have_sanitized_reasons(monkeypatch, observation, envelope, expected):
    mock_provider(monkeypatch, envelope)
    with pytest.raises(ValueError, match=expected) as error:
        call_provider(observation)
    assert "private" not in str(error.value)


def test_rejected_key_and_blank_key_do_not_log_credential(monkeypatch, observation):
    captured = mock_provider(monkeypatch, {"error": "private-test-key"}, http_status=401)
    with pytest.raises(ValueError, match="rejected") as error:
        call_provider(observation)
    assert "private-test-key" not in str(error.value)
    assert captured["closed"]
    with pytest.raises(ValueError, match="Enter your OpenAI API key"):
        run_external("markdown", "Act", observation, model="test")
