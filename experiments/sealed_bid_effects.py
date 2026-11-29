"""Extract per-auction outcomes and paired effects from a completed sealed_bid run."""

import argparse
import csv
import json
from collections import defaultdict
from math import sqrt
from pathlib import Path
from statistics import mean, stdev
from zipfile import ZipFile

from experiments.sealed_bid import ARMS, FIRST, MECHANISMS, SECOND

METRICS = ("utility", "win_percent", "revenue", "efficiency_percent")


def outcome(archive, scenario, mechanism, arm):
    identifier = scenario["scenario"]
    entry = f"{identifier}/{mechanism}/{arm}.json"
    export = json.loads(archive.read(entry))
    run = export["run"]
    result = run["results"]
    order = scenario["bidder_order"].split("/")
    rows = {r["bidder_id"]: r for r in result["outcomes"]}
    bids = {name: rows[name]["bid"] for name in order if rows[name]["bid"] is not None}
    tied = [name for name, bid in bids.items() if bid == max(bids.values())]
    winner = tied[0]
    payments = dict.fromkeys(order, 0)
    if mechanism == FIRST:
        payments[winner] = bids[winner]
    elif mechanism == SECOND:
        payments[winner] = max((v for k, v in bids.items() if k != winner), default=0)
    else:
        payments.update(bids)
    if (
        run["status"] != "settled"
        or run["reserve_price"] != 0
        or export["events"][-1]["payload"]["results"] != result
        or result["winner_id"] != winner
        or result["revenue"] != sum(payments.values())
        or any(
            row["valuation"] != int(scenario[k])
            or row["won"] != (k == winner)
            or row["payment"] != payments[k]
            or row["utility"] != int(scenario[k]) * (k == winner) - payments[k]
            for k, row in rows.items()
        )
    ):
        raise ValueError(f"Settlement disagrees with the independent check in {entry}")
    focal = rows["aster"]
    return {
        "scenario_index": int(identifier) - 1,
        "scenario": identifier,
        "seed": int(scenario["seed"]),
        "mechanism": mechanism,
        "arm": arm,
        "bidder_order": scenario["bidder_order"],
        "aster_valuation": focal["valuation"],
        "birch_valuation": rows["birch"]["valuation"],
        "cedar_valuation": rows["cedar"]["valuation"],
        "aster_bid": focal["bid"],
        "birch_bid": rows["birch"]["bid"],
        "cedar_bid": rows["cedar"]["bid"],
        "winner_id": winner,
        "top_bid_tie": int(len(tied) > 1),
        "won": int(focal["won"]),
        "payment": focal["payment"],
        "utility": focal["utility"],
        "revenue": result["revenue"],
        "efficiency": rows[winner]["valuation"] / max(r["valuation"] for r in rows.values()),
    }


def metric_value(row, metric):
    if metric == "win_percent":
        return 100 * row["won"]
    if metric == "efficiency_percent":
        return 100 * row["efficiency"]
    return row[metric]


def paired_effects(groups):
    for mechanism in MECHANISMS:
        baseline = groups[mechanism, "fixed_80"]
        for arm in ARMS:
            records = groups[mechanism, arm]
            if baseline.keys() != records.keys():
                raise ValueError("Missing paired scenario")
            for metric in METRICS:
                values = [metric_value(records[i], metric) for i in baseline]
                references = [metric_value(row, metric) for row in baseline.values()]
                diffs = [a - b for a, b in zip(values, references, strict=True)]
                delta = mean(diffs)
                half_width = 1.96 * stdev(diffs) / sqrt(len(diffs))
                yield {
                    "mechanism": mechanism,
                    "arm": arm,
                    "metric": metric,
                    "pairs": len(diffs),
                    "baseline_mean": f"{mean(references):.6f}",
                    "arm_mean": f"{mean(values):.6f}",
                    "paired_change": f"{delta:.6f}",
                    "ci95_low": f"{delta - half_width:.6f}",
                    "ci95_high": f"{delta + half_width:.6f}",
                }


def write_rows(path, records):
    stream = iter(records)
    first = next(stream)
    with path.open("w", newline="") as target:
        writer = csv.DictWriter(target, fieldnames=list(first))
        writer.writeheader()
        writer.writerow(first)
        writer.writerows(stream)


def extract(directory):
    with (directory / "scenarios.csv").open(newline="") as src:
        scenarios = list(csv.DictReader(src))
    if len(scenarios) < 2 or len({row["scenario"] for row in scenarios}) != len(scenarios):
        raise ValueError("Paired effects require at least two distinct scenarios and no duplicates")
    groups = defaultdict(dict)
    per_run = []
    with ZipFile(directory / "exports.zip") as archive:
        if len(archive.infolist()) != len(scenarios) * len(MECHANISMS) * len(ARMS):
            raise ValueError("Unexpected number of exported runs")
        for scenario in scenarios:
            for mechanism in MECHANISMS:
                for arm in ARMS:
                    row = outcome(archive, scenario, mechanism, arm)
                    per_run.append(row)
                    groups[mechanism, arm][row["scenario_index"]] = row
    write_rows(directory / "outcomes.csv", per_run)
    write_rows(directory / "paired_effects.csv", paired_effects(groups))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="Directory with scenarios.csv and exports.zip")
    extract(parser.parse_args().directory)
