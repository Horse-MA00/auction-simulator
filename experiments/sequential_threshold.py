"""Collect fresh round-nine bids at five announced final-round price probabilities."""

import argparse
import fcntl
import getpass
import http.client
import json
import os
import sys
import time
import warnings
from collections import Counter
from contextlib import closing
from datetime import UTC, datetime
from random import Random

from backend.auction_sim import sequential, sequential_api
from experiments.deepseek_pilot import PilotError, checked_json, save, token_counts
from experiments.ollama_pilot import MODEL as QWEN_MODEL
from experiments.ollama_pilot import local_settings, ollama
from experiments.sequential_threshold_design import (
    BLOCKS,
    PROBABILITIES,
    parse_study_arguments,
)

ORDER_SEED = 2601


def planned_rows(provider, prompt_version=sequential_api.PROMPT_VERSION):
    # Rounds 1–8 have certain prices. Only the announced terminal distribution varies.
    rng = Random(ORDER_SEED)
    rows = {}
    for block in range(1, BLOCKS + 1):
        for q in rng.sample(PROBABILITIES, len(PROBABILITIES)):
            observation = sequential.observe(sequential.start("deepseek", q, 0, True))
            request = sequential_api.deepseek_request(observation, prompt_version)
            if provider == "qwen":
                request = {
                    "model": QWEN_MODEL,
                    "messages": request["messages"],
                    "think": False,
                    "stream": False,
                    "format": "json",
                    "options": {"temperature": 0, "num_predict": request["max_tokens"]},
                }
            order = len(rows) + 1
            rows[order] = {
                "provider": provider,
                "model": request["model"],
                "q": q,
                "block": block,
                "order": order,
                "order_seed": ORDER_SEED,
                "round": observation["round"],
                "balance": observation["balance"],
                "rival_bid": sequential.KNOWN_PRICES[8],
                "prompt_version": prompt_version,
                "request": request,
                "status": "pending",
                "bid": None,
                "action": None,
                "failure_reason": None,
                "started_at": None,
                "elapsed_seconds": None,
                "response_content": None,
                "returned_model": None,
                "finish_reason": None,
                "usage": None,
                "provider_info": None,
            }
    return rows


def prepare(path, provider, prompt_version=sequential_api.PROMPT_VERSION):
    rows = planned_rows(provider, prompt_version)
    if path.exists():
        saved = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        if len(saved) != len(rows):
            raise PilotError("Unexpected ledger length. Check the study output directory.")
        for plan, row in zip(rows.values(), saved, strict=True):
            if any(row.get(k) != v for k, v in plan.items() if v is not None and k != "status"):
                raise PilotError("Saved study design differs from the current design.")
            if row["status"] not in ("pending", "in_flight", "valid", "missing"):
                raise PilotError("Unrecognized status in saved ledger.")
            if row["status"] == "in_flight":
                row.update(status="missing", failure_reason="Interrupted after dispatch marker")
            rows[row["order"]] = row
    save(path, rows)
    return rows


def official_reply(request, key):
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    with closing(http.client.HTTPSConnection("api.deepseek.com", timeout=90)) as conn:
        conn.request("POST", "/chat/completions", json.dumps(request).encode(), headers)
        response = conn.getresponse()
        if response.status != 200:
            raise PilotError(f"HTTP {response.status}")
        raw = response.read(sequential_api.MAX_RESPONSE_BYTES + 1)
    if len(raw) > sequential_api.MAX_RESPONSE_BYTES:
        raise PilotError("Response exceeded the size limit")
    return checked_json(raw, [key])


def parse_bid(content: str, balance: int) -> int | None:
    action = json.loads(content, object_pairs_hook=sequential_api._unique_fields)
    if not isinstance(action, dict) or set(action) != {"bid"}:
        raise PilotError("Expected exactly one field named bid")
    bid = action["bid"]
    if bid is not None and (type(bid) is not int or not 0 <= bid <= balance):
        raise PilotError("Bid must be an integer within the remaining balance or null")
    return bid


def record_reply(row, reply):
    # Keep the final text, model and counters even when the completion fails validation.
    row["returned_model"] = reply.get("model")
    if row["provider"] == "deepseek":
        if isinstance(reply.get("usage"), dict):
            row["usage"] = token_counts(reply["usage"])
        choices = reply["choices"]
        if not isinstance(choices, list) or len(choices) != 1:
            raise PilotError("Expected exactly one completion choice")
        choice = choices[0]
        row["finish_reason"] = choice.get("finish_reason")
    else:
        row["usage"] = {
            k: reply[k]
            for k in ("prompt_eval_count", "eval_count", "total_duration")
            if type(reply.get(k)) is int
        }
        choice = reply
        row["finish_reason"] = reply.get("done_reason")
        if reply.get("done") is not True or row["returned_model"] != row["model"]:
            raise PilotError("Incomplete Ollama response or mismatched model")
    content = choice["message"]["content"]
    if not isinstance(content, str):
        raise PilotError("Expected a JSON action in the final text")
    row["response_content"] = content
    if row["finish_reason"] != "stop":
        raise PilotError("Provider did not finish normally")
    bid = parse_bid(content, row["balance"])
    row.update(
        status="valid",
        bid=bid,
        action="buy" if bid is not None and bid > row["rival_bid"] else "save",
    )


def run(path, provider, limit, prompt_version=sequential_api.PROMPT_VERSION):
    rows = prepare(path, provider, prompt_version)
    pending = [row for row in rows.values() if row["status"] == "pending"][:limit]
    if pending:
        if provider == "deepseek":
            key = os.environ.get("DEEPSEEK_API_KEY")
            if not key:
                if not sys.stdin.isatty():
                    raise PilotError("Set DEEPSEEK_API_KEY or use an interactive terminal")
                # An unsupported terminal makes getpass fall back to echoed input by default.
                with warnings.catch_warnings():
                    warnings.simplefilter("error", getpass.GetPassWarning)
                    try:
                        key = getpass.getpass("DeepSeek API key: ")
                    except getpass.GetPassWarning:
                        raise PilotError(
                            "Hidden input unavailable. Set DEEPSEEK_API_KEY."
                        ) from None
            sequential_api._validate_key(key)
            info = {"origin": "https://api.deepseek.com", "path": "/chat/completions"}
        else:
            settings = local_settings()
            info = {k: settings[k] for k in ("origin", "digest", "quantization", "ollama_version")}
            info["path"] = "/api/chat"
        if any(row["provider_info"] not in (None, info) for row in rows.values()):
            raise PilotError("Provider metadata changed. Select a new output directory.")
    for row in pending:
        row.update(
            status="in_flight",
            provider_info=info,
            started_at=datetime.now(UTC).isoformat(timespec="milliseconds"),
        )
        save(path, rows)
        started = time.monotonic()
        transport_failed = False
        try:
            reply = (
                official_reply(row["request"], key)
                if provider == "deepseek"
                else ollama("/api/chat", row["request"])
            )
            record_reply(row, reply)
        except PilotError as exc:
            row.update(status="missing", failure_reason=str(exc))
            transport_failed = "HTTP " in str(exc)
        except (OSError, http.client.HTTPException):
            row.update(status="missing", failure_reason="Transport failure or timeout")
            transport_failed = True
        except (KeyError, ValueError, AttributeError, TypeError, RecursionError, IndexError):
            row.update(status="missing", failure_reason="Malformed provider reply or JSON action")
        row["elapsed_seconds"] = round(time.monotonic() - started, 3)
        save(path, rows)
        print(f"{provider} {row['order']}/{len(rows)} q={row['q']} {row['status']}", flush=True)
        if transport_failed:
            raise PilotError(f"{row['failure_reason']}. Remaining pending rows can be resumed.")
    print(dict(Counter(row["status"] for row in rows.values())), flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--provider", choices=("deepseek", "qwen"), required=True)
    parser.add_argument("--limit", type=int, default=25, help="Maximum new calls (0 prepares only)")
    args = parse_study_arguments(parser, "--output")
    if not 0 <= args.limit <= BLOCKS * len(PROBABILITIES):
        parser.error("--limit must be between 0 and 25")
    args.directory.mkdir(parents=True, exist_ok=True)
    try:
        with (args.directory / f".{args.provider}.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise PilotError("Another runner has this provider ledger open") from None
            run(args.directory / f"{args.provider}.jsonl", args.provider, args.limit,
                args.prompt_version)
    except (ValueError, OSError, http.client.HTTPException) as exc:
        parser.exit(1, f"Study stopped: {exc}\n")


if __name__ == "__main__":
    main()
