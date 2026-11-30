"""Paired sealed-auction pilot. Run without flags to prepare the three arms offline."""

import argparse
import fcntl
import http.client
import json
import math
import os
import re
from collections import Counter
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, uuid5

from backend.auction_sim.agents import make_message, observe
from backend.auction_sim.comparison import TrialRequest, trial_config
from backend.auction_sim.external_agents import SUMMARY_INSTRUCTION, brief_summary
from backend.auction_sim.receiver import Receiver
from backend.auction_sim.storage import Store
from examples.sealed_strategy import Strategy
from experiments.deepseek_pilot_summary import DEFAULT_DIRECTORY
from experiments.sealed_bid import DEFAULT_SEED, EXPERIMENT_ADMIN, FOCAL, MECHANISMS

ROOT = Path(__file__).resolve().parents[1]
INSTRUCTIONS = (ROOT / "examples/Agent.md").read_text(encoding="utf-8").strip()
FORMAT = (
    "You act as the focal bidder. Position is zero-based and earlier positions win ties. "
    "Return only a JSON object, with exactly type and payload. Choose either "
    '{"type":"bid","payload":{"amount":INTEGER}} with 0 <= amount <= budget, or '
    '{"type":"abstain","payload":{"reason":"a nonempty reason, at most 160 characters"}}.'
)
FIELDS_TO_OMIT = {"strategy", "control_action", "session_id", "all_responded"}
MAX_RESPONSE = 256 * 1024


class PilotError(ValueError):
    """A safe diagnostic suitable for saving in an experiment record."""


def messages(observation, with_summary=False):
    instructions = INSTRUCTIONS + "\n\n" + FORMAT
    if with_summary:
        instructions += (
            ' Wrap that action in {"decision": ACTION, "summary": STRING}. ' + SUMMARY_INSTRUCTION
        )
    return [
        {"role": "system", "content": instructions},
        {"role": "user", "content": json.dumps(observation, sort_keys=True)},
    ]


def open_trial(receiver, arm, mechanism, index, seed, with_summary=False):
    run_id = uuid5(NAMESPACE_URL, f"FPY/deepseek-pilot/{seed}/{index}/{mechanism}/{arm}")
    trial = TrialRequest(request_id=run_id, seed=seed, scenario_index=index, mechanism=mechanism)
    config = trial_config(trial, markdown=False)
    state = receiver.create(config, EXPERIMENT_ADMIN, run_id=str(run_id))
    while state["next_actor"] != FOCAL:
        state = receiver.advance(str(run_id), EXPERIMENT_ADMIN)
    obs = observe(state, FOCAL)
    projected = {k: v for k, v in asdict(obs).items() if k not in FIELDS_TO_OMIT}
    # Normalize tuple-valued fields to the JSON arrays received by external strategies.
    projected = json.loads(json.dumps(projected))
    row = {
        "seed": seed,
        "scenario_index": index,
        "mechanism": mechanism,
        "arm": arm,
        "run_id": str(run_id),
        "bidder_order": [b.id for b in config.bidders],
        "valuations": {b.id: b.valuation for b in config.bidders},
        "valuation": obs.valuation,
        "observation": projected,
        "prompt": messages(projected, with_summary)
        if arm in ("deepseek", "offline_fixture")
        else None,
        "status": "pending",
        "completed": False,
        "failure_reason": None,
        "action": None,
        "request_settings": None,
        "returned_model": None,
        "usage": None,
        "finish_reason": None,
        "result": None,
        "won": None,
        "utility": None,
        "revenue": None,
        "efficiency": None,
    }
    if with_summary and arm == "deepseek":
        row["decision_note"] = None
    return row, obs


def settle(receiver, obs, row):
    decision = row["action"]
    if (
        not isinstance(decision, dict)
        or set(decision) != {"type", "payload"}
        or decision["type"] not in ("bid", "abstain")
        or not isinstance(decision["payload"], dict)
    ):
        raise PilotError("Expected one sealed bidder action with type and payload")
    message = make_message(obs, decision["type"], decision["payload"])
    receipt = receiver.receive(obs.session_id, message.model_dump(), actor=FOCAL)
    if not receipt["accepted"]:
        raise PilotError(receipt["error"])
    result = receiver.execute(obs.session_id, EXPERIMENT_ADMIN)["results"]
    focal = next(outcome for outcome in result["outcomes"] if outcome["bidder_id"] == FOCAL)
    allocated_value = sum(outcome["valuation"] for outcome in result["outcomes"] if outcome["won"])
    row.update(
        status="completed",
        completed=True,
        failure_reason=None,
        result=result,
        won=focal["won"],
        utility=focal["utility"],
        revenue=result["revenue"],
        efficiency=allocated_value / max(row["valuations"].values()),
    )


def save(path, rows):
    # Replace the whole small ledger atomically. The dispatch marker reaches disk before HTTP.
    with NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as handle:
        for row in rows.values():
            handle.write(json.dumps(row, sort_keys=True, allow_nan=False) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(handle.name, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def prepare(receiver, path, fixture, seed, with_summary=False):
    rows, observations = {}, {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if row["run_id"] in rows:
                raise PilotError("Duplicate trial in ledger")
            rows[row["run_id"]] = row
    prior_ids = set(rows)
    if seed is None:
        seed = next(iter(rows.values()))["seed"] if rows else DEFAULT_SEED
    arm = "offline_fixture" if fixture else "deepseek"
    for index in range(10):
        for mechanism in MECHANISMS:
            for strategy in ("fixed_80", "python_best_response", arm):
                template, obs = open_trial(receiver, strategy, mechanism, index, seed, with_summary)
                identity = template["run_id"]
                row = rows.setdefault(identity, template)
                observations[identity] = obs
                for field in (
                    "seed",
                    "scenario_index",
                    "mechanism",
                    "arm",
                    "observation",
                    "valuations",
                    "bidder_order",
                    "prompt",
                ):
                    if template[field] != row[field]:
                        raise PilotError(
                            "Trial design changed. Select a separate output directory."
                        )
                if strategy == arm or row["completed"]:
                    continue
                if strategy == "fixed_80":
                    message = receiver.bidder.act(obs)
                    row["action"] = {"type": message.type, "payload": message.payload}
                else:
                    row["action"] = Strategy().act(row["observation"])
                settle(receiver, obs, row)
    if prior_ids - observations.keys():
        raise PilotError("Output contains a different pilot or fixture design")
    save(path, rows)
    return rows, observations


def gateway(args):
    url = urlsplit(args.origin or "")
    if (
        url.scheme != "https"
        or not url.hostname
        or url.username is not None
        or url.password is not None
        or url.path not in ("", "/")
        or url.query
        or url.fragment
    ):
        raise PilotError("Supply the confirmed HTTPS origin, without credentials or a path")
    if (
        not re.fullmatch(r"/[A-Za-z0-9%/_.~:-]+", args.path)
        or args.path.startswith("//")
        or not args.model
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,191}", args.model)
    ):
        raise PilotError("Supply a valid chat completions path and the provider-issued model ID")
    # Get credentials only from the environment. Never include header values in trial data.
    headers = {"Content-Type": "application/json"}
    secrets = []
    used = {"host", "content-length", "connection", "transfer-encoding", "content-type"}
    entries = [(args.key_header, args.key_env, args.key_scheme)]
    for spec in args.header_env:
        name, sep, env_name = spec.partition("=")
        if not sep:
            raise PilotError("Extra headers use HEADER=ENV_VAR")
        entries.append((name, env_name, ""))
    for name, env_name, scheme in entries:
        if not re.fullmatch(r"[A-Za-z0-9-]+", name) or name.lower() in used:
            raise PilotError("Invalid, restricted or duplicate gateway header name")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", env_name):
            raise PilotError("Invalid gateway environment variable name")
        value = os.environ.get(env_name, "")
        if not value or not value.isascii() or not value.isprintable():
            raise PilotError(f"Set a printable credential or header value in {env_name}")
        if scheme and not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", scheme):
            raise PilotError("Invalid authorization scheme")
        headers[name] = f"{scheme} {value}" if scheme else value
        secrets.append(value)
        used.add(name.lower())
    settings = {
        "origin": f"https://{url.netloc}",
        "path": args.path,
        "model": args.model,
        "temperature": 0,
        "max_tokens": args.max_tokens,
        "response_format": {"type": "json_object"},
    }
    if args.disable_thinking:
        settings["thinking"] = {"type": "disabled"}
    return (url.hostname, url.port), headers, secrets, settings


def checked_json(raw, secrets):
    def reject_constant(_):
        raise PilotError("Non-finite numbers are invalid JSON")

    data = json.loads(raw, parse_constant=reject_constant)
    remaining = [data]
    while remaining:
        item = remaining.pop()
        if isinstance(item, dict):
            remaining.extend(item)
            remaining.extend(item.values())
        elif isinstance(item, list):
            remaining.extend(item)
        elif isinstance(item, str) and any(secret in item for secret in secrets):
            raise PilotError("Gateway response contained a supplied credential or header value")
        elif isinstance(item, float) and not math.isfinite(item):
            raise PilotError("Numeric value exceeds the supported range")
    return data


def completion(target, headers, secrets, settings, row):
    body = {key: settings[key] for key in ("model", "temperature", "max_tokens", "response_format")}
    if "thinking" in settings:
        body["thinking"] = settings["thinking"]
    body["messages"] = row["prompt"]
    # HTTPSConnection performs one request and never follows redirects or reads proxy variables.
    with closing(http.client.HTTPSConnection(*target, timeout=90)) as conn:
        try:
            conn.request("POST", settings["path"], json.dumps(body).encode(), headers)
            response = conn.getresponse()
            if response.status != 200:
                raise PilotError(f"HTTP {response.status}")
            raw = response.read(MAX_RESPONSE + 1)
        except (OSError, http.client.HTTPException):
            raise PilotError(
                "Transport failure. Upstream completion and billing are unknown."
            ) from None
    if len(raw) > MAX_RESPONSE:
        raise PilotError("Response exceeded the size limit")
    try:
        data = checked_json(raw, secrets)
        # Save only the model identifier, token counters and model answer. Discard reasoning text.
        # If an upstream gateway accidentally echoes a credential, discard the entire response.
        if not isinstance(data, dict):
            raise PilotError("Expected a chat completions response object")
        model = data.get("model")
        if isinstance(model, str):
            row["returned_model"] = model[:200]
        usage = data.get("usage")
        if isinstance(usage, dict):
            row["usage"] = token_counts(usage)
        choices = data["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise PilotError("Expected one chat completion choice")
        choice = choices[0]
        reason = choice.get("finish_reason")
        row["finish_reason"] = reason[:64] if isinstance(reason, str) else None
        if row["finish_reason"] != "stop":
            raise PilotError("Provider did not finish the decision normally")
        content = choice["message"]["content"]
        if not isinstance(content, str) or len(content) > 16384:
            raise PilotError("Missing or oversized model action")
        answer = checked_json(content, secrets)
        if "decision_note" in row:
            if not isinstance(answer, dict) or not isinstance(answer.get("decision"), dict):
                raise PilotError("Missing decision in summary-mode response")
            text = brief_summary(answer.get("summary"))
            row["decision_note"] = {"source": "model", "text": text} if text else None
            answer = answer["decision"]
        row["action"] = answer
    except (
        TypeError,
        KeyError,
        IndexError,
        AttributeError,
        RecursionError,
        UnicodeError,
        json.JSONDecodeError,
    ):
        raise PilotError("Unreadable provider response or invalid JSON action") from None


def token_counts(usage):
    counts = {}
    for key, value in usage.items():
        if type(value) is int and value >= 0 and "token" in key:
            counts[key] = value
        elif isinstance(value, dict) and key.endswith("_tokens_details"):
            counts[key] = token_counts(value)
    return counts


def run(args, receiver, path, connection):
    rows, observations = prepare(receiver, path, args.fixture, args.seed, args.decision_summary)
    if args.live:
        settings = connection[-1]
        for row in rows.values():
            prior = row["request_settings"]
            if prior is None or prior == settings:
                continue
            # Preserve truncated requests when disabling thinking for the remaining cases.
            truncated_request = (
                row["status"] == "failed"
                and row["finish_reason"] == "length"
                and "thinking" not in prior
                and settings == {**prior, "thinking": {"type": "disabled"}}
            )
            if not truncated_request:
                raise PilotError(
                    "Gateway or model settings changed. Use a separate output directory."
                )
    calls = 0
    for identity, row in rows.items():
        if row["arm"] not in ("deepseek", "offline_fixture"):
            continue
        if row["status"] == "dispatched":
            row.update(
                status="unknown", failure_reason="Interrupted after dispatch; billing unknown"
            )
            save(path, rows)
        if row["status"] == "received":
            try:
                settle(receiver, observations[identity], row)
            except PilotError as exc:
                row.update(status="failed", failure_reason=str(exc))
            save(path, rows)
        if args.live and row["failure_reason"] in ("HTTP 401", "HTTP 403"):
            if not args.resume_auth:
                raise PilotError("Correct credentials, then explicitly resume with --resume-auth")
            if calls < args.limit:
                row.setdefault("prior_auth_rejections", []).append(row["failure_reason"])
                row.update(status="pending", failure_reason=None)
        if row["status"] != "pending" or not (args.live or args.fixture) or calls >= args.limit:
            continue
        if args.fixture:
            # A zero-credit bid tests typed JSON and the receiver independently of both policies.
            row["action"] = {"type": "bid", "payload": {"amount": 0}}
        else:
            row.update(status="dispatched", request_settings=settings)
            save(path, rows)
            calls += 1
            try:
                completion(*connection, row)
            except PilotError as exc:
                row.update(status="failed", failure_reason=str(exc))
                save(path, rows)
                raise PilotError(f"Stopped at scenario {row['scenario_index']}: {exc}") from None
        row["status"] = "received"
        save(path, rows)
        try:
            settle(receiver, observations[identity], row)
        except PilotError as exc:
            row.update(status="failed", failure_reason=str(exc))
        save(path, rows)
    print(
        json.dumps(
            {
                "rows": str(path),
                "new_live_requests": calls,
                "status": dict(Counter(row["status"] for row in rows.values())),
            }
        )
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Pilot ledger directory")
    parser.add_argument(
        "--seed", type=int, help="Default to the saved ledger seed or 0 for new runs"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="Prepare programmed arms (default)")
    mode.add_argument("--fixture", action="store_true", help="Settle a separate offline test arm")
    mode.add_argument("--live", action="store_true", help="Send requests to the specified gateway")
    parser.add_argument(
        "--decision-summary",
        action="store_true",
        help="Request a one-sentence model explanation; use a separate ledger",
    )
    parser.add_argument("--origin", help="Confirmed provider HTTPS origin")
    parser.add_argument("--path", default="/v1/chat/completions", help="Gateway endpoint path")
    parser.add_argument("--model", help="Provider-issued model ID")
    parser.add_argument("--key-env", default="DEEPSEEK_API_KEY", help="Key environment variable")
    parser.add_argument("--key-header", default="Authorization")
    parser.add_argument("--key-scheme", default="Bearer", help="Use an empty value for raw keys")
    parser.add_argument("--header-env", action="append", default=[], metavar="HEADER=ENV_VAR")
    parser.add_argument(
        "--resume-auth",
        action="store_true",
        help="After correcting credentials, retry a definitive HTTP 401/403",
    )
    parser.add_argument("--limit", type=int, default=30, help="Maximum new live requests this run")
    parser.add_argument("--max-tokens", type=int, default=2048)
    parser.add_argument(
        "--disable-thinking",
        action="store_true",
        help="Request DeepSeek non-thinking mode for structured bidding",
    )
    args = parser.parse_args()
    if args.seed is not None and not 0 <= args.seed <= 2**31 - 1:
        parser.error("seed must be in the range 0–2147483647")
    if not 0 <= args.limit <= 30 or not 1 <= args.max_tokens <= 65536:
        parser.error("limit must be 0–30 and max-tokens must be 1–65536")
    if args.resume_auth and not args.live:
        parser.error("--resume-auth requires --live")
    directory = args.output or (
        DEFAULT_DIRECTORY.with_name("fixture") if args.fixture else DEFAULT_DIRECTORY
    )
    directory.mkdir(parents=True, exist_ok=True)
    try:
        connection = gateway(args) if args.live else None
        with (
            (directory / ".pilot.lock").open("a") as lock,
            closing(Store("sqlite:///:memory:")) as store,
        ):
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise PilotError("Another pilot runner owns this ledger") from None
            store.initialize()
            run(args, Receiver(store), directory / "rows.jsonl", connection)
    except ValueError as exc:
        parser.exit(1, f"Pilot stopped: {exc}\n")


if __name__ == "__main__":
    main()
