"""Run a bidder's versioned program or instructions against one private observation."""

import http.client
import json
from dataclasses import asdict
from threading import BoundedSemaphore

from pydantic import ValidationError
from pydantic_monty import Monty, MontyError

from .agents import Observation
from .models import AbstainPayload, BidPayload, EmptyPayload, PackageBidsPayload

SUMMARY_INSTRUCTION = (
    "Alongside the action, give one short sentence in summary (at most 240 characters) "
    "naming the public rule or observation that supports your choice."
)


def brief_summary(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text if 0 < len(text) <= 240 and text.isprintable() else None


SOURCE_BYTES = 32 * 1024
DECISION_BYTES = 16 * 1024
# A pool per invocation gives each uploaded program a fresh worker; bound concurrent workers.
_PYTHON_SLOTS = BoundedSemaphore(4)
_RULES = {
    "first_price_sealed_bid": "The eligible highest bidder wins and pays its own bid.",
    "second_price_sealed_bid": (
        "The eligible highest bidder wins and pays the greater of reserve and runner-up bid."
    ),
    "all_pay_sealed_bid": "Every submitted bid is paid. The eligible highest bidder wins.",
    "english_auction": "Raise publicly by at least the minimum or pass. The winner pays its bid.",
    "dutch_auction": "Accept the current descending price or wait. The winner pays that price.",
    "japanese_auction": "Stay at the ascending price or exit permanently. Last active bidder wins.",
    "xor_combinatorial": (
        "Bid on alternative packages. Each bidder can win at most one disjoint package "
        "and pays its own winning package bid. Allocation maximizes total eligible bids."
    ),
}
_ACTIONS = {
    "english_auction": ("bid", "pass"),
    "dutch_auction": ("accept", "wait"),
    "japanese_auction": ("stay", "drop_out"),
    "xor_combinatorial": ("package_bids", "abstain"),
}
_PROVIDERS = {
    "openai": ("OpenAI", "api.openai.com", "/v1/responses"),
    "openrouter": ("OpenRouter", "openrouter.ai", "/api/v1/responses"),
}


class AgentFailure(ValueError):
    """A public outcome code and a safe explanation, independent of provider response text."""

    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status


def provider_name(provider: str) -> str:
    if provider not in _PROVIDERS:
        raise ValueError("Choose OpenAI or OpenRouter")
    return _PROVIDERS[provider][0]


def validate_provider_key(provider: str, api_key: str | None) -> str:
    """Check the credential locally before claiming a paid turn or contacting the provider."""
    name = provider_name(provider)
    if not api_key or len(api_key) > 1024 or not all(33 <= ord(ch) <= 126 for ch in api_key):
        raise ValueError(f"Enter your {name} API key to run this agent")
    if provider == "openrouter" and (not api_key.startswith("sk-or-v1-") or api_key == "sk-or-v1-"):
        raise ValueError("Enter an OpenRouter API key for this run")
    if provider == "openai" and api_key.startswith("sk-or-"):
        raise ValueError("This run requires an OpenAI API key")
    return api_key


def _check_text(kind: str, source: str) -> None:
    if kind not in ("python", "markdown"):
        raise ValueError("Choose a Python or Markdown agent")
    if not isinstance(source, str) or not source.strip() or "\x00" in source:
        raise ValueError("Upload a nonempty UTF-8 text file")
    try:
        size = len(source.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError("Upload a valid UTF-8 text file") from None
    if size > SOURCE_BYTES:
        raise ValueError("Agent source exceeds 32 KiB")


def _sandbox(source: str, observation: dict | None) -> object:
    if not _PYTHON_SLOTS.acquire(blocking=False):
        raise ValueError("All Python workers are busy. Retry the turn.")
    try:
        limits = {
            "max_memory": 8 * 1024 * 1024,
            "max_feed_duration_secs": 1.0,
            "max_suspensions": 64,
            "max_recursion_depth": 64,
            "max_total_sleep_secs": 0.0,
        }
        with Monty(max_processes=1, request_timeout=3.0) as pool:
            with pool.checkout(limits=limits, os_policy={"sleep": "call_host"}) as session:
                # The guest has no mounts, external lookups, host functions or OS handler.
                # Discard guest print output. It may contain private bidder information.
                def discard(stream, text):
                    pass

                session.feed_run(source + "\nNone", print_callback=discard)
                if observation is None:
                    return session.feed_run(
                        "isinstance(Strategy, type) and isinstance(getattr(Strategy, 'act', None), "
                        "type(lambda: None))",
                        print_callback=discard,
                    )
                return session.feed_run(
                    "import json\njson.dumps(Strategy().act(observation))",
                    inputs={"observation": observation},
                    print_callback=discard,
                )
    except (MontyError, OSError, RuntimeError, ValueError, TimeoutError):
        # Exceptions include guest-controlled messages and potentially private observations.
        raise ValueError("Python strategy failed to load or run within sandbox limits") from None
    finally:
        _PYTHON_SLOTS.release()


def validate_source(kind: str, source: str) -> None:
    """Validate an upload. Even class definition and import-time code execute in the guest."""
    _check_text(kind, source)
    if kind == "python" and _sandbox(source, None) is not True:
        raise ValueError("Define class Strategy with an act(self, observation) method")


def _object(properties: dict) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def _schema(mechanism: str) -> dict:
    amount = {"type": "integer"}
    package = _object(
        {"item_ids": {"type": "array", "items": {"type": "string"}}, "amount": amount}
    )
    payloads = {
        "bid": _object({"amount": amount}),
        "abstain": _object({"reason": {"type": "string"}}),
        "package_bids": _object({"bids": {"type": "array", "items": package}}),
    }
    choices = [
        _object(
            {
                "type": {"type": "string", "enum": [action]},
                "payload": payloads.get(action, _object({})),
            }
        )
        for action in _ACTIONS.get(mechanism, ("bid", "abstain"))
    ]
    return _object({"decision": {"anyOf": choices}, "summary": {"type": "string"}})


def _provider_response(provider: str, body: dict, api_key: str) -> dict:
    # Fixed hostname, TLS and no redirects. Never forward a key to an operator-supplied URL.
    name, host, path = _PROVIDERS[provider]
    connection = http.client.HTTPSConnection(host, timeout=25)
    if provider == "openrouter":
        body = {**body, "provider": {"require_parameters": True}}
    try:
        connection.request(
            "POST",
            path,
            body=json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        )
        response = connection.getresponse()
        if response.status >= 300:
            if response.status in (401, 403):
                raise AgentFailure(
                    "key_rejected", f"{name} rejected the API key or its permissions"
                )
            if response.status == 402:
                raise AgentFailure(
                    "payment_required", f"Check available credits and spending limits on {name}."
                )
            if response.status == 429:
                raise AgentFailure(
                    "rate_limited", f"{name} quota or rate limit reached. Check the key and retry."
                )
            if response.status in (400, 404, 422):
                raise AgentFailure(
                    "request_rejected",
                    f"{name} rejected this request. Check model access and structured output.",
                )
            if response.status in (408, 504):
                raise AgentFailure("timeout", f"{name} request timed out")
            raise ValueError(f"{name} request failed (HTTP {response.status})")
        raw = response.read(131073)
        if len(raw) > 131072:
            raise ValueError(f"{name} response exceeded the size limit")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError(f"{name} returned an invalid response")
        return result
    except TimeoutError:
        raise AgentFailure("timeout", f"{name} request timed out") from None
    except (http.client.HTTPException, OSError):
        raise ValueError(f"{name} connection failed or timed out") from None
    except (UnicodeError, json.JSONDecodeError, RecursionError):
        raise ValueError(f"{name} returned an unreadable response") from None
    finally:
        connection.close()


def _llm_decision(
    source: str, observation: dict, provider: str, api_key: str | None, model: str | None,
    usage: dict | None,
) -> object:
    api_key = validate_provider_key(provider, api_key)
    name = provider_name(provider)
    if not model or len(model) > 128:
        raise ValueError(f"Choose a model for your {name} agent")
    mechanism = observation["mechanism"]
    instructions = (
        "You are the bidder scheduled to act in an auction simulator. "
        f"{_RULES[mechanism]} Prices and budgets are integer credits. "
        "Ties follow the configured bidder order. Use your agent instructions and the supplied "
        "observation to choose one legal action. Do not exceed your available budget. "
        + SUMMARY_INSTRUCTION
    )
    result = _provider_response(
        provider,
        {
            "model": model,
            "store": False,
            "instructions": instructions,
            "input": json.dumps({"agent_instructions": source, "observation": observation}),
            "max_output_tokens": 2048,
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "bidder_decision",
                    "strict": True,
                    "schema": _schema(mechanism),
                }
            },
        },
        api_key,
    )
    token_usage = result.get("usage")
    if usage is not None and isinstance(token_usage, dict):
        for key in ("input_tokens", "output_tokens"):
            value = token_usage.get(key)
            if type(value) is int and 0 <= value < 2**31:
                usage[key] = value
    if result.get("error") or result.get("status") == "failed":
        raise AgentFailure("failed", f"{name} could not generate a decision")
    if result.get("status") != "completed":
        raise AgentFailure("incomplete", f"{name} returned an incomplete response")
    try:
        texts = []
        for item in result["output"]:
            if item["type"] == "message":
                for part in item["content"]:
                    if part["type"] == "refusal":
                        raise AgentFailure("refused", f"{name} declined this decision")
                    if part["type"] == "output_text":
                        texts.append(part["text"])
        if len(texts) != 1 or len(texts[0]) > DECISION_BYTES:
            raise AgentFailure("invalid", f"Expected one structured {name} decision")
        answer = json.loads(texts[0])
        decision = answer["decision"]
        if not isinstance(decision, dict) or set(decision) != {"type", "payload"}:
            raise AgentFailure("invalid", "Expected a structured bidder decision")
        if json.dumps(api_key)[1:-1] in json.dumps(decision):
            raise AgentFailure("invalid", f"{name} returned an invalid decision")
        summary = brief_summary(answer.get("summary"))
        if summary and api_key not in summary:
            decision = {**decision, "summary": summary}
        return decision
    except (TypeError, KeyError, json.JSONDecodeError, RecursionError):
        raise AgentFailure("invalid", f"{name} returned an invalid decision") from None


def run_external(
    kind: str,
    source: str,
    observation: Observation,
    *,
    provider: str = "openai",
    api_key: str | None = None,
    model: str | None = None,
    usage: dict | None = None,
) -> dict:
    """Return a bidder action for the receiver to bind to its turn and validate."""
    _check_text(kind, source)
    fields = asdict(observation)
    # Internal run and adapter identifiers do not inform a bidder's decision.
    for key in ("strategy", "control_action", "session_id", "all_responded"):
        fields.pop(key)
    if kind == "python":
        raw = _sandbox(source, fields)
        if not isinstance(raw, str) or len(raw) > DECISION_BYTES:
            raise AgentFailure(
                "invalid", "Python strategy returned an oversized or invalid decision"
            )
        try:
            decision = json.loads(raw)
        except (ValueError, RecursionError):
            raise AgentFailure("invalid", "Python strategy returned an invalid decision") from None
    else:
        decision = _llm_decision(source, fields, provider, api_key, model, usage)
    summary = brief_summary(decision.pop("summary", None)) if isinstance(decision, dict) else None
    if not isinstance(decision, dict) or set(decision) != {"type", "payload"}:
        raise AgentFailure("invalid", "Return a decision with exactly type and payload")
    action = decision["type"]
    if action not in _ACTIONS.get(observation.mechanism, ("bid", "abstain")):
        raise AgentFailure("invalid", "Agent selected an action unavailable in this auction")
    validator = {"bid": BidPayload, "abstain": AbstainPayload, "package_bids": PackageBidsPayload}
    try:
        payload = validator.get(action, EmptyPayload).model_validate(decision["payload"])
    except ValidationError:
        raise AgentFailure("invalid", "Agent decision payload is invalid") from None
    result = {"type": action, "payload": payload.model_dump()}
    if summary:
        result["summary"] = summary
    return result
