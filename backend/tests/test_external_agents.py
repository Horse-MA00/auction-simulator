"""External bidder adapters return the same action shape as an assigned human bidder."""

import json

import pytest

from backend.auction_sim import external_agents
from backend.auction_sim.agents import Observation
from backend.auction_sim.external_agents import run_external, validate_source

ROUTER = {
    "provider": "openrouter",
    "api_key": "sk-or-v1-unit-test-only",
    "model": "example/test-model",
}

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


def call_provider(observation, usage=None, *, api_key="private-test-key", model="test-model", **kw):
    return run_external(
        "markdown",
        "Bid your valuation.",
        observation,
        api_key=api_key,
        model=model,
        usage=usage,
        **kw,
    )


@pytest.mark.parametrize(
    ("options", "host", "path"),
    [({}, "api.openai.com", "/v1/responses"), (ROUTER, "openrouter.ai", "/api/v1/responses")],
    ids=["default-openai", "openrouter"],
)
def test_markdown_uses_structured_decisions_and_minimal_observation(
    monkeypatch, observation, options, host, path
):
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
    assert call_provider(observation, usage, **options) == {
        **decision,
        "summary": "I chose an affordable bid.",
    }
    assert usage == {"input_tokens": 90, "output_tokens": 11}
    assert request["host"] == host
    assert (request["method"], request["path"]) == ("POST", path)
    api_key = options.get("api_key", "private-test-key")
    assert request["headers"]["Authorization"] == f"Bearer {api_key}"
    body = request["body"]
    assert body["model"] == options.get("model", "test-model")
    if options:
        assert body["provider"] == {"require_parameters": True}
    else:
        assert "provider" not in body
    assert body["store"] is False and body["text"]["format"]["strict"] is True
    assert body["text"]["format"]["type"] == "json_schema"
    assert api_key not in json.dumps(body)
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


@pytest.mark.parametrize(
    ("provider", "api_key"),
    [
        ("openai", ROUTER["api_key"]),
        ("openrouter", "sk-proj-unit-test-only"),
        ("openrouter", "sk-or-v1-"),
        ("openrouter", "sk-or-v1-contains whitespace"),
        ("openrouter", None),
        ("https://untrusted.example", ROUTER["api_key"]),
    ],
)
def test_invalid_provider_credentials_are_rejected_before_connecting(
    monkeypatch, observation, provider, api_key
):
    request = mock_provider(monkeypatch, {})
    with pytest.raises(ValueError) as error:
        call_provider(observation, provider=provider, api_key=api_key)
    assert not request
    if api_key:
        assert api_key not in str(error.value)


@pytest.mark.parametrize(
    ("http_status", "status", "message"),
    [
        (400, "request_rejected", "structured output"),
        (401, "key_rejected", "API key"),
        (402, "payment_required", "credits"),
        (403, "key_rejected", "permissions"),
        (404, "request_rejected", "model access"),
        (408, "timeout", "timed out"),
        (429, "rate_limited", "rate limit"),
    ],
)
def test_openrouter_http_failures(monkeypatch, observation, http_status, status, message):
    request = mock_provider(
        monkeypatch, {"error": {"message": ROUTER["api_key"]}}, http_status=http_status
    )
    with pytest.raises(external_agents.AgentFailure, match=message) as error:
        call_provider(observation, **ROUTER)
    assert error.value.status == status
    assert "OpenRouter" in str(error.value)
    assert ROUTER["api_key"] not in str(error.value)
    assert request["closed"]


def test_openrouter_discards_private_generation_error(monkeypatch, observation):
    mock_provider(
        monkeypatch,
        {"status": "failed", "error": {"code": "server_error", "message": ROUTER["api_key"]}},
    )
    with pytest.raises(external_agents.AgentFailure, match="OpenRouter") as error:
        call_provider(observation, **ROUTER)
    assert error.value.status == "failed"
    assert ROUTER["api_key"] not in str(error.value)


def test_provider_cannot_echo_credential_in_action_payload(monkeypatch, observation):
    text = json.dumps({
        "decision": {"type": "abstain", "payload": {"reason": ROUTER["api_key"]}},
        "summary": "I chose to abstain.",
    })
    mock_provider(monkeypatch, {"status": "completed", "output": [
        {"type": "message", "content": [{"type": "output_text", "text": text}]},
    ]})
    with pytest.raises(external_agents.AgentFailure, match="invalid decision") as error:
        call_provider(observation, **ROUTER)
    assert ROUTER["api_key"] not in str(error.value)


def test_redirect_is_a_failed_request(monkeypatch, observation):
    request = mock_provider(monkeypatch, {}, http_status=307)
    with pytest.raises(ValueError, match=r"OpenRouter request failed \(HTTP 307\)"):
        call_provider(observation, **ROUTER)
    assert request["host"] == "openrouter.ai" and request["closed"]
