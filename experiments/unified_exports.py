"""Export validated cases and provider usage for the unified four-model study."""

import argparse
import csv
import json
from collections import Counter, defaultdict
from decimal import Decimal
from pathlib import Path

from experiments import (
    router_mechanisms,
    router_sealed,
    router_threshold,
    unified_client,
    unified_sequential,
)
from experiments import unified_analysis as analysis
from experiments.unified_batch import OUT


def read(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


# Fixed headers also describe a finished batch with no validated rows in a phase.
CSV_FIELDS = {
    "checkpoint-decisions.csv": (
        "model", "prompt", "order", "block", "low_price_probability_percent", "token_cap",
        "bid", "action", "buy_ev", "save_ev", "expected_utility", "optimal_expected_utility",
        "expected_regret", "post_hoc_summary",
    ),
    "auction-outcomes.csv": (
        "model", "mechanism", "case", "focal_actions_json", "realised_utility", "benchmark_basis",
        "evaluated_utility", "best_response_utility", "utility_gap",
    ),
    "campaign-outcomes.csv": (
        "model", "checkpoint", "chance", "seed", "status", "valid_decisions", "expected_decisions",
        "round9_balance", "round9_bid", "round9_status", "realized_total_utility", "final_balance",
    ),
    "coverage.csv": ("model", "phase", "planned", "valid", "unscored", "skipped"),
}


def csv_file(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_FIELDS[path.name])
        writer.writeheader()
        writer.writerows(rows)


def _source_records(out, model):
    v2 = router_threshold.model_directory(out, model)
    return {
        "v1_bids": (unified_sequential.v1_path(out, model), 25),
        "v2_bids": (v2 / "bids.jsonl", 25),
        "v2_notes": (v2 / "rationales.jsonl", 25),
        "sealed": (router_sealed.model_directory(out, model) / "rows.jsonl", 30),
        "mechanisms": (router_mechanisms.ledger_path(out, model), 20),
        "trajectories": (unified_sequential.trajectory_path(out, model), 4),
    }


def _utility_type(mechanism):
    return (
        "expected over rival valuations"
        if mechanism in router_sealed.MECHANISMS
        else "realised against fixed rival policies"
    )


def performance_rows(out, models):
    bids, outcomes = [], []
    for model in models:
        for version in ("v1", "v2"):
            records = analysis.checkpoint_rows(out, version, model)
            for order, r in records.items():
                q = r["q"]
                bids.append(
                    {
                        "model": model,
                        "prompt": version,
                        "order": order,
                        "block": r["block"],
                        "low_price_probability_percent": q,
                        "token_cap": unified_client.CAP,
                        "bid": r["bid"] if r["bid"] is not None else "abstain",
                        "action": r["action"],
                        "buy_ev": 30,
                        "save_ev": q / 2,
                        "expected_utility": r["expected_utility"],
                        "optimal_expected_utility": r["optimal_expected_utility"],
                        "expected_regret": r["expected_regret"],
                        "post_hoc_summary": r.get("summary"),
                    }
                )
        mechanisms = analysis.auction_rows(out, model)
        actions = {}
        for row in read(router_sealed.model_directory(out, model) / "rows.jsonl"):
            if row["status"] == "completed":
                actions[row["mechanism"], row["scenario_index"]] = [row["action"]]
        for row in read(router_mechanisms.ledger_path(out, model)):
            if row["status"] == "completed":
                actions[row["mechanism"], row["scenario_index"]] = [
                    t["action"] for t in row["turns"]
                ]
        for mechanism, cases in mechanisms.items():
            for index, case in sorted(cases.items()):
                outcomes.append(
                    {
                        "model": model,
                        "mechanism": mechanism,
                        "case": index + 1,
                        "focal_actions_json": json.dumps(
                            actions[mechanism, index], separators=(",", ":")
                        ),
                        "realised_utility": case["utility"],
                        "benchmark_basis": _utility_type(mechanism),
                        "evaluated_utility": case["optimal_utility"] - case["gap"],
                        "best_response_utility": case["optimal_utility"],
                        "utility_gap": case["gap"],
                    }
                )
    paths = unified_sequential.summarize_trajectories(out, models)
    return bids, outcomes, [p for p in paths if p["status"] == "completed"]


def _prior_ids(checkpoint_dir):
    ids = set()
    if checkpoint_dir is None:
        return ids
    for model in (unified_client.MODELS[1], unified_client.MODELS[3]):
        prior = router_threshold.model_directory(checkpoint_dir, model)
        for name in ("bids.jsonl", "rationales.jsonl"):
            ids.update((model, r["response_id"])
                       for r in read(prior / name) if r.get("response_id"))
    return ids


def _usage_bin():
    return {
        "responses": 0,
        "responses_with_cost": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "responses_with_token_counts": 0,
        "reported_usd": None,
    }


def _add_usage(totals, usage):
    totals["responses"] += 1
    if all(type(usage.get(k)) is int for k in ("completion_tokens", "prompt_tokens")):
        totals["responses_with_token_counts"] += 1
        for k in ("prompt_tokens", "completion_tokens"):
            totals[k] += usage[k]
    if usage.get("cost") is not None:
        totals["responses_with_cost"] += 1
        totals["reported_usd"] = (totals["reported_usd"] or Decimal(0)) + Decimal(
            str(usage["cost"])
        )


def collect_usage(out, models, reused_checkpoints=None):
    prior = _prior_ids(reused_checkpoints)
    seen = set()
    model_usage = defaultdict(_usage_bin)
    source_usage = defaultdict(_usage_bin)
    ledger_counts = []
    for model in models:
        for phase, (path, expected) in _source_records(out, model).items():
            rows = read(path)
            statuses = Counter(row["status"] for row in rows)
            if len(rows) != expected or any(
                s in statuses for s in ("active", "pending", "in_flight", "dispatched", "received")
            ):
                raise ValueError(f"Unfinished ledger: {path}")
            n_valid = sum(statuses[x] for x in ("completed", "valid"))
            ledger_counts.append(
                {
                    "model": model,
                    "phase": phase,
                    "planned": expected,
                    "valid": n_valid,
                    "unscored": expected - n_valid,
                    "skipped": statuses["skipped"],
                }
            )
            for row in rows:
                responses = (
                    [t["reply"] for t in row["turns"] if t.get("reply")]
                    if "turns" in row
                    else [row]
                )
                for response in responses:
                    ident = response.get("id") or response.get("response_id")
                    if not ident:
                        continue
                    key = model, ident
                    if key in seen:
                        raise ValueError("Repeated provider response ID within the unified study")
                    seen.add(key)
                    reused = key in prior
                    if reused and phase not in {"v2_bids", "v2_notes"}:
                        raise ValueError("A non-checkpoint phase contains an archived response")
                    source = ("deepseek_official" if model == unified_client.DEEPSEEK
                              else "openrouter")
                    if reused_checkpoints is not None:
                        source = ("reused_" if reused else "fresh_") + source
                    usage = response.get("usage") or {}
                    for group in (model_usage[model], source_usage[source]):
                        _add_usage(group, usage)
    return {
        "unique_responses": len(seen),
        "per_source": dict(source_usage),
        "per_model": dict(model_usage),
    }, ledger_counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=OUT)
    parser.add_argument("--reused-checkpoints", type=Path,
                        help="Earlier checkpoint directory for identifying reused provider charges")
    args = parser.parse_args()
    out = args.directory
    usage, coverage = collect_usage(out, unified_client.MODELS, args.reused_checkpoints)
    bids, auctions, paths = performance_rows(out, unified_client.MODELS)
    csv_file(out / "checkpoint-decisions.csv", bids)
    csv_file(out / "auction-outcomes.csv", auctions)
    csv_file(out / "campaign-outcomes.csv", paths)
    csv_file(out / "coverage.csv", coverage)
    (out / "usage.json").write_text(json.dumps(usage, default=str, indent=2) + "\n")
    print(
        "Validated checkpoint decisions:",
        len(bids),
        "settled auction episodes:",
        len(auctions),
        "settled ten-round paths (including controls):",
        len(paths),
    )
    print(json.dumps(usage, default=str))


if __name__ == "__main__":
    main()
