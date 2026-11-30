"""Summarize the public auction records offline, using only the standard library."""

import argparse
import csv
from collections import Counter, defaultdict
from math import isclose, sqrt
from pathlib import Path
from statistics import mean, stdev

DATA = Path(__file__).resolve().parents[1] / "datasets"


def read_rows(path):
    with path.open(encoding="utf-8", newline="") as source:
        return list(csv.DictReader(source))


def checkpoint_scores(bids, counts):
    cells = defaultdict(list)
    for row in bids:
        model, prompt = row["model"], row["prompt"]
        q = int(row["low_price_probability_percent"])
        bid = row["bid"]
        buy = bid != "abstain" and int(bid) > 50
        save_ev = q / 2
        gap = max(30, save_ev) - (30 if buy else save_ev)
        if row["action"] != ("buy" if buy else "save") or float(row["expected_regret"]) != gap:
            raise ValueError(f"Checkpoint score differs at {model}, {prompt}, order {row['order']}")
        counts[model, prompt + "_bids"] += 1
        if row["post_hoc_summary"]:
            counts[model, prompt + "_notes"] += 1
        cells[model, prompt, q].append((buy, gap))
    for (model, prompt, q), values in sorted(cells.items()):
        buys, gaps = zip(*values, strict=True)
        yield dict(
            model=model,
            prompt=prompt,
            probability_percent=q,
            valid=len(gaps),
            buy=sum(buys),
            optimal=gaps.count(0),
            mean_expected_regret=mean(gaps),
        )


def auction_scores(auctions, models, counts):
    mechanisms = defaultdict(lambda: {model: {} for model in models})
    for row in auctions:
        model, mechanism = row["model"], row["mechanism"]
        case, gap = int(row["case"]), float(row["utility_gap"])
        expected = float(row["best_response_utility"]) - float(row["evaluated_utility"])
        if case in mechanisms[mechanism][model] or not isclose(gap, expected, abs_tol=1e-9):
            raise ValueError(
                f"Duplicate auction or inconsistent gap at {model}, {mechanism}, {case}"
            )
        mechanisms[mechanism][model][case] = gap
        phase = "sealed" if mechanism.endswith("_sealed_bid") else "mechanisms"
        counts[model, phase] += 1
    for mechanism, by_model in sorted(mechanisms.items()):
        common = set.intersection(*(set(records) for records in by_model.values()))
        for model, records in sorted(by_model.items()):
            paired = [records[case] for case in sorted(common)]
            yield dict(
                mechanism=mechanism,
                model=model,
                available=len(records),
                available_optimal=sum(gap == 0 for gap in records.values()),
                common_cases=len(common),
                common_optimal=paired.count(0) if paired else "",
                common_mean_gap=mean(paired) if paired else "",
            )


def control_gains():
    folder = DATA / "sealed-bid-controls"
    scenarios = {r["scenario"] for r in read_rows(folder / "scenarios.csv")}
    groups = defaultdict(dict)
    for r in read_rows(folder / "outcomes.csv"):
        cell = groups[r["mechanism"], r["arm"]]
        if r["scenario"] in cell:
            raise ValueError(f"Duplicate control scenario in {r['mechanism']}, {r['arm']}")
        cell[r["scenario"]] = int(r["utility"])
    for (mechanism, arm), cell in sorted(groups.items()):
        baseline = groups[mechanism, "fixed_80"]
        if cell.keys() != scenarios or baseline.keys() != scenarios:
            raise ValueError(f"Unpaired control scenarios in {mechanism}, {arm}")
        diffs = [value - baseline[scenario] for scenario, value in cell.items()]
        delta = mean(diffs)
        half_width = 1.96 * stdev(diffs) / sqrt(len(diffs))
        yield dict(
            mechanism=mechanism,
            arm=arm,
            pairs=len(diffs),
            paired_change=delta,
            ci95_low=delta - half_width,
            ci95_high=delta + half_width,
        )


def analyze():
    folder = DATA / "unified-4096"
    coverage = read_rows(folder / "coverage.csv")
    models = sorted({row["model"] for row in coverage})
    counts = Counter()
    checkpoint = list(checkpoint_scores(read_rows(folder / "checkpoint-decisions.csv"), counts))
    auctions = list(auction_scores(read_rows(folder / "auction-outcomes.csv"), models, counts))
    campaigns = read_rows(folder / "campaign-outcomes.csv")
    for row in campaigns:
        if row["model"] in models:
            counts[row["model"], "trajectories"] += 1
    for row in coverage:
        key = (row["model"], row["phase"])
        if counts[key] != int(row["valid"]) or counts[key] + int(row["unscored"]) != int(
            row["planned"]
        ):
            raise ValueError(f"Coverage differs for {key}")

    controls = list(control_gains())
    print(f"Checkpoint bids: {sum(r['valid'] for r in checkpoint)}.")
    for model in models:
        cells = [r for r in checkpoint if r["model"] == model]
        for prompt in sorted({r["prompt"] for r in cells}):
            version = [r for r in cells if r["prompt"] == prompt]
            optimal = sum(r["optimal"] for r in version)
            valid = sum(r["valid"] for r in version)
            print(f"  {model} {prompt}: {optimal}/{valid} optimal")
    print(f"Settled auctions: {sum(r['available'] for r in auctions)}.")
    completed = sum(counts[model, "trajectories"] for model in models)
    print(f"Completed campaigns: {completed} model and {len(campaigns) - completed} programmed.")
    print(f"Programmed sealed-bid auctions: {sum(r['pairs'] for r in controls)}.")
    return {"checkpoint-scores": checkpoint, "auction-scores": auctions, "control-gains": controls}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Directory for three derived CSV tables")
    args = parser.parse_args()
    tables = analyze()
    if args.output:
        args.output.mkdir(parents=True, exist_ok=True)
        for name, rows in tables.items():
            with (args.output / f"{name}.csv").open("w", encoding="utf-8", newline="") as target:
                writer = csv.DictWriter(target, fieldnames=list(rows[0]), lineterminator="\n")
                writer.writeheader()
                writer.writerows(rows)


if __name__ == "__main__":
    main()
