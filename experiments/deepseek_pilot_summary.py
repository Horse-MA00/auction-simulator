"""Summarize one saved DeepSeek pilot ledger offline, pairing on seed, profile and mechanism."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

DEFAULT_DIRECTORY = Path(__file__).resolve().parents[1] / "output/deepseek-pilot/pilot"
ARMS = ("fixed_80", "python_best_response", "deepseek")
FIRST, SECOND, ALL_PAY = ("first_price_sealed_bid", "second_price_sealed_bid", "all_pay_sealed_bid")
MECHANISMS = (FIRST, SECOND, ALL_PAY)


def settled(row):
    return row["status"] == "completed" and row["completed"] is True and row["result"] is not None


def live_request(row):
    return row["arm"] == "deepseek" and bool((row["request_settings"] or {}).get("model"))


def focal_outcome(row):
    focal = row["observation"]["actor"]
    (outcome,) = (item for item in row["result"]["outcomes"] if item["bidder_id"] == focal)
    action = row["action"]
    bid = action["payload"]["amount"] if action["type"] == "bid" else None
    if (
        action["type"] not in ("bid", "abstain")
        or outcome["bid"] != bid
        or outcome["valuation"] != row["valuation"]
        or outcome["won"] != row["won"]
        or outcome["utility"] != row["utility"]
        or outcome["utility"] != outcome["valuation"] * outcome["won"] - outcome["payment"]
    ):
        raise ValueError(f"Action or focal outcome disagrees with settlement in {row['run_id']}")
    return outcome


def arm_metrics(outcomes, mechanism):
    bids = [row["bid"] for row in outcomes if row["bid"] is not None]
    metrics = {
        "matched_cases": len(outcomes),
        "submitted_bids": len(bids),
        "abstentions": len(outcomes) - len(bids),
        "mean_submitted_bid": mean(bids) if bids else None,
        "mean_utility": mean(row["utility"] for row in outcomes) if outcomes else None,
        "wins": sum(row["won"] for row in outcomes),
        "win_rate": mean(row["won"] for row in outcomes) if outcomes else None,
    }
    if mechanism == SECOND:
        metrics["truthful_bids"] = sum(row["bid"] == row["valuation"] for row in outcomes)
    if mechanism == ALL_PAY:
        metrics["zero_bids"] = bids.count(0)
    return metrics


def make_trace(group, ledger_hash):
    model = group["deepseek"]
    return {
        "ledger_sha256": ledger_hash,
        **{
            key: model[key]
            for key in (
                "seed",
                "scenario_index",
                "mechanism",
                "bidder_order",
                "valuations",
                "observation",
                "prompt",
                "request_settings",
                "returned_model",
                "usage",
                "finish_reason",
            )
        },
        "arms": {
            arm: {
                key: row[key]
                for key in (
                    "run_id",
                    "status",
                    "failure_reason",
                    "action",
                    "result",
                    "decision_note",
                )
                if key in row
            }
            for arm in ARMS
            if (row := group.get(arm))
        },
    }


def summarize(source):
    ledger_hash = hashlib.sha256(source).hexdigest()
    groups = defaultdict(dict)
    status = Counter()
    for line in source.splitlines():
        row = json.loads(line)
        group = groups[row["seed"], row["scenario_index"], row["mechanism"]]
        if row["arm"] in group:
            raise ValueError(f"Duplicate arm {row['arm']} for {row['run_id']}")
        if row["mechanism"] not in MECHANISMS:
            raise ValueError(f"Unknown pilot mechanism {row['mechanism']}")
        if group:
            reference = next(iter(group.values()))
            if any(
                row[key] != reference[key] for key in ("valuations", "bidder_order", "observation")
            ):
                raise ValueError(f"Unmatched trial inputs for {row['run_id']}")
        group[row["arm"]] = row
        status[row["status"]] += 1

    summary = {
        "ledger_sha256": ledger_hash,
        "row_count": status.total(),
        "status_counts": status,
        "matched_cases": 0,
        "mechanisms": {},
    }
    first_matched = first_attempt = None
    for mechanism in MECHANISMS:
        statuses = defaultdict(Counter)
        matched = {arm: [] for arm in ARMS}
        attempts = 0
        case_ids = []
        for (seed, index, kind), group in sorted(groups.items()):
            if kind != mechanism:
                continue
            for arm, row in group.items():
                statuses[arm][row["status"]] += 1
            model = group.get("deepseek")
            if not model or not live_request(model):
                continue
            attempts += 1
            first_attempt = first_attempt or group
            if model["finish_reason"] != "stop" or not all(
                arm in group and settled(group[arm]) for arm in ARMS
            ):
                continue
            rivals = set()
            for arm in ARMS:
                bids = {item["bidder_id"]: item["bid"] for item in group[arm]["result"]["outcomes"]}
                del bids[model["observation"]["actor"]]
                rivals.add(tuple(sorted(bids.items())))
            if len(rivals) != 1:
                raise ValueError(f"Unmatched rival bids for {model['run_id']}")
            first_matched = first_matched or group
            case_ids.append({"seed": seed, "scenario_index": index})
            for arm in ARMS:
                matched[arm].append(focal_outcome(group[arm]))
        summary["mechanisms"][mechanism] = {
            "status_counts_by_arm": statuses,
            "model_cases_dispatched": attempts,
            "matched_cases": len(case_ids),
            "matched_case_ids": case_ids,
            "arms": {arm: arm_metrics(outcomes, mechanism) for arm, outcomes in matched.items()},
        }
        summary["matched_cases"] += len(case_ids)
    sample = first_matched or first_attempt
    return summary, make_trace(sample, ledger_hash) if sample else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "directory",
        nargs="?",
        type=Path,
        default=DEFAULT_DIRECTORY,
        help="Directory with rows.jsonl, also receives summary.json and sample_trace.json",
    )
    directory = parser.parse_args().directory
    summary, trace = summarize((directory / "rows.jsonl").read_bytes())
    for name, data in (("summary.json", summary), ("sample_trace.json", trace)):
        (directory / name).write_text(
            json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8"
        )
    print(f"{summary['matched_cases']} matched cases across {summary['row_count']} ledger rows")


if __name__ == "__main__":
    main()
