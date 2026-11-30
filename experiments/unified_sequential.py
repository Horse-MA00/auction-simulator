"""Replicate the archived v1 threshold and seed-11 sequential studies at a common cap."""

import fcntl
import json
from datetime import UTC, datetime
from urllib.parse import quote

from backend.auction_sim import sequential, sequential_api
from experiments import router_threshold
from experiments.deepseek_pilot import save
from experiments.sequential_threshold import parse_bid
from experiments.sequential_threshold_design import STUDIES
from experiments.unified_client import CAP

VERSION = STUDIES["v1"][0]
STARTS = ((True, 80), (True, 40), (False, 80), (False, 40))
SEED = 11


def v1_path(out, model):
    return out / "threshold-v1" / quote(model, safe="") / "bids.jsonl"


def run_v1(model, out):
    from experiments.unified_client import decide

    path = v1_path(out, model)
    path.parent.mkdir(parents=True, exist_ok=True)
    plan = router_threshold.bid_plan(model, VERSION)
    with (path.parent / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return router_threshold.collect(
            path, router_threshold.read_ledger(path, plan), router_threshold.bid_result, send=decide
        )


def trajectory_path(out, model):
    return out / "trajectories" / (quote(model, safe="") + ".jsonl")


def _messages(state):
    return sequential_api.deepseek_request(sequential.observe(state), VERSION)["messages"]


def schedule():
    """Interleave both probabilities at each round, starting with the checkpoint pair."""
    return [(cp, q, rnd) for cp in (True, False)
            for rnd in range(9 if cp else 1, sequential.ROUNDS + 1) for q in (80, 40)]


def _validated_bid(reply, balance):
    if reply["finish_reason"] != "stop":
        raise ValueError("Provider did not finish the decision normally")
    return parse_bid(reply["text"], balance)


def _settlement(state):
    return {
        "history": state["history"],
        "total_utility": state["total_utility"],
        "balance": state["balance"],
    }


def _load_trajectories(path, model, *, recover=False):
    originals = [json.loads(s) for s in path.read_bytes().splitlines()] if path.exists() else None
    rows, states = {}, {}
    if originals is not None and len(originals) != len(STARTS):
        raise ValueError("Unexpected sequential campaign count")
    for index, (cp, q) in enumerate(STARTS):
        key = (cp, q)
        template = {
            "model": model,
            "checkpoint": cp,
            "chance": q,
            "seed": SEED,
            "prompt_version": VERSION,
            "max_tokens": CAP,
        }
        row = (
            originals[index]
            if originals is not None
            else {**template, "status": "pending", "turns": []}
        )
        if any(row[k] != v for k, v in template.items()):
            raise ValueError("Prior campaign ledger has a different design")
        if row["status"] not in {"pending", "active", "missing", "completed"}:
            raise ValueError("Unknown campaign status")
        state = sequential.start(model, q, SEED, cp)
        for turn in row["turns"]:
            if turn["round"] != state["round"] or turn["messages"] != _messages(state):
                raise ValueError("Prior campaign observation differs from replay")
            if turn.get("reply") and turn["reply"]["request_settings"]["max_tokens"] != CAP:
                raise ValueError("Recorded sequential completion had a different token cap")
            if turn["status"] == "in_flight":
                if turn is not row["turns"][-1]:
                    raise ValueError("An in-flight decision must be the last recorded turn")
                if not recover:
                    break
                turn.update(
                    status="missing", failure="Interrupted after dispatch; inference status unknown"
                )
                row.update(status="missing", failure=turn["failure"])
            if turn["status"] == "missing":
                if row["status"] != "missing" or turn is not row["turns"][-1]:
                    raise ValueError("Failed decision must close its campaign")
                break
            bid = _validated_bid(turn["reply"], state["balance"])
            if turn["status"] != "valid" or turn["bid"] != bid:
                raise ValueError("Recorded sequential decision differs from reply")
            state = sequential.advance(state, bid)
        if (row["status"] == "completed") != (state["round"] == sequential.ROUNDS + 1):
            raise ValueError("Inconsistent campaign completion status")
        if row["status"] == "completed" and row["result"] != _settlement(state):
            raise ValueError("Campaign outcome differs from replay")
        states[key], rows[key] = state, row
    return rows, states


def run_trajectories(model, out):
    from experiments.unified_client import decide

    path = trajectory_path(out, model)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        jobs = schedule()
        rows, states = _load_trajectories(path, model, recover=True)
        save(path, rows)
        for cp, q, rnd in jobs:
            row, state = rows[cp, q], states[cp, q]
            if row["status"] in {"missing", "completed"} or rnd < state["round"]:
                continue
            if state["round"] != rnd:
                raise ValueError("Campaign must progress one round at a time")
            turn = {
                "round": rnd,
                "balance_before": state["balance"],
                "messages": _messages(state),
                "status": "in_flight",
                "started_at": datetime.now(UTC).isoformat(),
            }
            row["turns"].append(turn)
            row["status"] = "active"
            save(path, rows)
            try:
                reply = decide(model, turn["messages"], max_tokens=CAP)
            except Exception as error:
                turn.update(
                    status="missing", failure=str(error), http_status=getattr(error, "status", None)
                )
                row.update(status="missing", failure=turn["failure"])
                save(path, rows)
                raise
            turn.update(reply=reply, finished_at=datetime.now(UTC).isoformat())
            try:
                bid = _validated_bid(reply, state["balance"])
            except (ValueError, KeyError, TypeError, RecursionError) as error:
                turn.update(status="missing", failure=str(error))
                row.update(status="missing", failure=turn["failure"])
            else:
                turn.update(status="valid", bid=bid)
                state = sequential.advance(state, bid)
                states[cp, q] = state
                if state["round"] > sequential.ROUNDS:
                    row.update(status="completed", result=_settlement(state))
            save(path, rows)
        return path


def summarize_trajectories(out, models):
    """Replay the four paths per model and run the three programmed policies from seed 11."""
    rows = []
    for cp in (True, False):
        for policy in ("fixed_80", "pacing", "dp"):
            for q in (80, 40):
                state = sequential.start(policy, q, SEED, cp)
                while state["round"] <= sequential.ROUNDS:
                    state = sequential.advance(state, sequential.programmed_bid(state))
                rows.append(_summary_row(policy, cp, q, "completed", state, []))
    for model in models:
        path = trajectory_path(out, model)
        stored, states = _load_trajectories(path, model)
        for cp, q in STARTS:
            row = stored[cp, q]
            rows.append(_summary_row(model, cp, q, row["status"], states[cp, q], row["turns"]))
    return rows


def _summary_row(model, cp, q, status, state, turns):
    history = state["history"]
    round9 = next((r for r in history if r["round"] == 9), None)
    done = status == "completed"
    return {
        "model": model,
        "checkpoint": cp,
        "chance": q,
        "seed": SEED,
        "status": status,
        "valid_decisions": sum(not r["inherited"] for r in history),
        "expected_decisions": 2 if cp else 10,
        "round9_balance": history[7]["balance_after"] if len(history) >= 8 else None,
        "round9_bid": round9["bid"] if round9 else None,
        "round9_status": "valid"
        if round9
        else next((t["status"] for t in turns if t["round"] == 9), "not_reached"),
        "realized_total_utility": state["total_utility"] if done else None,
        "final_balance": state["balance"] if done else None,
    }
