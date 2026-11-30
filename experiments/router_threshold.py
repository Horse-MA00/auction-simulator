"""Repeat the v2 round-nine checkpoint experiment and collect separate, post-bid notes."""

import fcntl
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from backend.auction_sim.sequential_api import _unique_fields
from experiments.deepseek_pilot import save
from experiments.sequential_threshold import parse_bid, planned_rows
from experiments.sequential_threshold_design import STUDIES
from experiments.unified_client import CAP

VERSION = STUDIES["v2"][0]
NOTE_INSTRUCTIONS = (
    "You are the bidder commenting on your own previously submitted bid in a sequential "
    "second-price auction. The original instructions, observation and locked bid are enclosed. "
    "Give your explanation of that bid in one or two short sentences, naming a specific rule, "
    "price or budget trade-off relevant to the choice. Return only a JSON object with a single "
    "string field named summary."
)
DESIGN = ("order", "block", "q", "order_seed", "round", "balance", "rival_bid", "prompt_version")


def model_directory(out: Path, model: str) -> Path:
    if "/" not in model or model.startswith("/") or model.endswith("/"):
        raise ValueError("Expected a provider/model identifier")
    return out / "threshold" / quote(model, safe="")


def bid_plan(model, version=VERSION):
    rows = {}
    for order, original in planned_rows("deepseek", version).items():
        rows[order] = {key: original[key] for key in DESIGN}
        rows[order].update(
            model=model, messages=original["request"]["messages"],
            max_tokens=CAP,
        )
    return rows


def score(action, q):
    # At this checkpoint buying earns 80 - 50 now and leaves 50, below both terminal
    # prices. Waiting keeps 100 and can win the terminal item only at its low price.
    buy_value, save_value = 30, 50 * q // 100
    attained = buy_value if action == "buy" else save_value
    optimum = max(buy_value, save_value)
    return {"expected_utility": attained, "optimal_expected_utility": optimum,
            "expected_regret": optimum - attained}


def bid_result(row):
    bid = parse_bid(row["response_content"], row["balance"])
    action = "buy" if bid is not None and bid > row["rival_bid"] else "save"
    return {"bid": bid, "action": action, **score(action, row["q"])}


def rationale_plan(bids):
    rows = {}
    for order, bid in bids.items():
        if bid["status"] in {"pending", "in_flight"}:
            raise ValueError("Complete the bid phase before requesting rationales")
        plan = {k: bid[k] for k in ("model", "q", "block", "order", "prompt_version")}
        if bid["status"] == "valid":
            original = bid["messages"]
            if bid["finish_reason"] != "stop" or any(
                bid[k] != value for k, value in bid_result(bid).items()
            ):
                raise ValueError("Stored bid differs from validated reply")
            inputs = {
                "original_bidder_instructions": original[0]["content"],
                "original_observation": json.loads(original[1]["content"]),
                "locked_bid": {"bid": bid["bid"]},
            }
            plan.update(locked_bid=inputs["locked_bid"], max_tokens=CAP, messages=[
                {"role": "system", "content": NOTE_INSTRUCTIONS},
                {"role": "user", "content": json.dumps(inputs, sort_keys=True)},
            ])
        else:
            plan.update(status="skipped", failure_reason="No validated bid to explain")
        rows[order] = plan
    return rows


def rationale_result(row):
    value = json.loads(row["response_content"], object_pairs_hook=_unique_fields)
    if not isinstance(value, dict) or set(value) != {"summary"}:
        raise ValueError("Expected a single summary field")
    summary = value["summary"]
    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("Expected nonempty explanation text")
    return {"summary": summary.strip()}


def read_ledger(path, plan):
    if not path.exists():
        return {order: {"status": "pending", **row} for order, row in plan.items()}
    saved = [json.loads(line) for line in path.read_bytes().splitlines()]
    if len(saved) != len(plan):
        raise ValueError(f"Unexpected number of entries in {path}")
    rows = {}
    for (order, expected), row in zip(plan.items(), saved, strict=True):
        # Historical v2 rows also store a nominal limit. The wire settings are checked separately.
        if expected.get("max_tokens") == CAP:
            legacy_limit = 192 if "locked_bid" in expected else 96
            if row.get("max_tokens") == legacy_limit:
                expected = {**expected, "max_tokens": legacy_limit}
        if any(row.get(k) != value for k, value in expected.items()):
            raise ValueError(f"Stored design differs from the original at {path}:{order}")
        if row["status"] not in {"pending", "in_flight", "valid", "missing", "skipped"}:
            raise ValueError(f"Unknown ledger status in {path}")
        if row["status"] == "skipped" and expected.get("status") != "skipped":
            raise ValueError(f"Unexpected skipped row in {path}")
        rows[order] = row
    return rows


def collect(path, rows, parse, *, send=None):
    from experiments.router_client import RouterError, decide

    send = send or decide

    for row in rows.values():
        reason = row.get("failure_reason", "")
        dns_failure = (row.get("http_status") == 0
                       and reason == "OpenRouter 0: transport failed: gaierror")
        rate_rejection = row.get("http_status") == 429 and "new-account-rpm/" in reason
        if (row["status"] == "missing" and not row.get("response_id")
                and (dns_failure or rate_rejection)):
            # In both cases no model inference occurred. Preserve the failed acquisition attempt.
            fields = ("started_at", "elapsed_seconds", "failure_reason", "http_status")
            row.setdefault("preinference_failures", []).append({
                key: row.pop(key) for key in fields
                if key in row
            })
            row["status"] = "pending"
        if row["status"] == "in_flight":
            row.update(status="missing", failure_reason="Interrupted after dispatch")
    save(path, rows)
    for row in rows.values():
        if row["status"] != "pending":
            continue
        row.update(status="in_flight", max_tokens=CAP, started_at=datetime.now(UTC).isoformat())
        save(path, rows)
        started = time.monotonic()
        try:
            answer = send(row["model"], row["messages"], max_tokens=row["max_tokens"])
        except RouterError as exc:
            row.update(status="missing", http_status=exc.status, failure_reason=str(exc),
                       elapsed_seconds=round(time.monotonic() - started, 3))
            save(path, rows)
            raise
        row.update(
            provider=answer["provider"], returned_model=answer["model"], response_id=answer["id"],
            request_settings=answer.get("request_settings"),
            finish_reason=answer["finish_reason"], usage=answer["usage"],
            response_content=answer["text"], elapsed_seconds=round(time.monotonic() - started, 3),
        )
        try:
            if row["finish_reason"] != "stop":
                raise ValueError("Provider did not finish normally")
            row.update(**parse(row), status="valid")
        except (ValueError, TypeError, RecursionError) as exc:
            row.update(status="missing", failure_reason=str(exc))
        save(path, rows)
        print(row["model"], path.stem, row["order"], row["status"], flush=True)
    return path


def run_model(model: str, out: Path, *, send=None):
    directory = model_directory(out, model)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "bids.jsonl"
    with (directory / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return collect(path, read_ledger(path, bid_plan(model)), bid_result, send=send)


def run_rationales(model: str, out: Path, *, send=None):
    directory = model_directory(out, model)
    with (directory / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        bids = read_ledger(directory / "bids.jsonl", bid_plan(model))
        path = directory / "rationales.jsonl"
        return collect(path, read_ledger(path, rationale_plan(bids)), rationale_result, send=send)
