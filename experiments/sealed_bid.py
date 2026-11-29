"""Compare sealed-bid strategies using AuctionLab exports from a local SQLite store."""

import argparse
import csv
import json
from bisect import bisect_left, bisect_right
from collections import defaultdict
from functools import cache
from math import sqrt
from pathlib import Path
from random import Random
from statistics import mean, stdev
from zipfile import ZIP_DEFLATED, ZipFile

from backend.auction_sim.agents import Observation, ScriptedBidder, make_message
from backend.auction_sim.models import RunConfig
from backend.auction_sim.receiver import Receiver
from backend.auction_sim.storage import Store

FIRST = "first_price_sealed_bid"
SECOND = "second_price_sealed_bid"
ALL_PAY = "all_pay_sealed_bid"
MECHANISMS = (FIRST, SECOND, ALL_PAY)
ARMS = ("fixed_80", "equilibrium", "best_response", "all_equilibrium")
BIDDERS = ("aster", "birch", "cedar")
VALUE_MAX = 1500
DEFAULT_SEED = 0
FOCAL = "aster"
EXPERIMENT_ADMIN = {"id": "local-experiment", "role": "admin"}


@cache
def win_counts(value_max: int, position: int, bidder_count: int) -> tuple[int, ...]:
    """Count opponent valuation profiles beaten by each integer bid, including ties."""
    opponent_bids = [4 * value // 5 for value in range(1, value_max + 1)]
    counts = []
    for bid in range(value_max + 1):
        earlier = bisect_left(opponent_bids, bid)
        later = bisect_right(opponent_bids, bid)
        counts.append(earlier**position * later ** (bidder_count - position - 1))
    return tuple(counts)


def best_response(obs: Observation) -> int | None:
    """Maximize expected utility against independently sampled Fixed 80% opponents."""
    assert obs.valuation is not None and obs.value_max is not None and obs.budget is not None
    assert obs.reserve_price == 0 and obs.valuation <= min(obs.budget, obs.value_max)
    value = obs.valuation
    if obs.mechanism == SECOND:
        return value  # Select truthful bidding among weakly optimal actions.
    counts = win_counts(obs.value_max, obs.position, obs.bidder_count)
    profiles = obs.value_max ** (obs.bidder_count - 1)
    best_bid, best_utility = None, 0
    for bid in range(value + 1):
        wins = counts[bid]
        paid = profiles if obs.mechanism == ALL_PAY else wins
        utility = value * wins - bid * paid
        # Strict comparison prefers abstention at zero and smaller bids at positive ties.
        if utility > best_utility:
            best_bid, best_utility = bid, utility
    return best_bid


class ExperimentBidder(ScriptedBidder):
    def act(self, obs: Observation):
        if obs.actor != FOCAL:
            return super().act(obs)
        bid = best_response(obs)
        if bid is None:
            return make_message(obs, "abstain", {"reason": "no_positive_expected_utility"})
        return make_message(obs, "bid", {"amount": bid})


def generate(directory: Path, samples: int, seed: int) -> None:
    directory.mkdir(parents=True)
    rng = Random(seed)
    store = Store("sqlite:///:memory:")
    try:
        store.initialize()
        receiver = Receiver(store)
        scripted = receiver.bidder
        best_reply = ExperimentBidder()
        with (
            ZipFile(directory / "exports.zip", "x", compression=ZIP_DEFLATED) as archive,
            (directory / "scenarios.csv").open("x", newline="") as scenarios,
        ):
            writer = csv.writer(scenarios)
            writer.writerow(["scenario", "seed", "value_max", "bidder_order", *BIDDERS])
            for index in range(samples):
                scenario = f"{index + 1:06d}"
                values = {bidder: rng.randint(1, VALUE_MAX) for bidder in BIDDERS}
                offset = index % len(BIDDERS)
                order = BIDDERS[offset:] + BIDDERS[:offset]
                writer.writerow([scenario, seed, VALUE_MAX, "/".join(order), *values.values()])
                for mechanism in MECHANISMS:
                    for arm in ARMS:
                        receiver.bidder = best_reply if arm == "best_response" else scripted
                        bidders = []
                        for bidder in order:
                            if arm == "all_equilibrium" or (
                                arm == "equilibrium" and bidder == FOCAL
                            ):
                                strategy = "equilibrium"
                            elif arm == "best_response" and bidder == FOCAL:
                                strategy = None  # The experiment adapter supplies this action.
                            else:
                                strategy = "fixed_80"
                            bidders.append({
                                "id": bidder, "name": bidder.title(), "valuation": values[bidder],
                                "budget": VALUE_MAX, "strategy": strategy,
                            })
                        config = RunConfig(
                            item_name=f"GPU time allocation | {scenario} | {arm}",
                            mechanism=mechanism, reserve_price=0, value_max=VALUE_MAX,
                            bidders=bidders,
                        )
                        run_id = receiver.create(config, EXPERIMENT_ADMIN)["id"]
                        receiver.execute(run_id, EXPERIMENT_ADMIN)
                        export = receiver.export(run_id, EXPERIMENT_ADMIN)
                        archive.writestr(f"{scenario}/{mechanism}/{arm}.json", json.dumps(export))
    finally:
        store.close()


def analyze(directory: Path) -> None:
    outcomes = defaultdict(dict)
    with (directory / "scenarios.csv").open(newline="") as source:
        scenarios = {row["scenario"]: row for row in csv.DictReader(source)}
    with ZipFile(directory / "exports.zip") as archive:
        for entry in archive.namelist():
            scenario, mechanism, filename = entry.split("/")
            arm = Path(filename).stem
            export = json.loads(archive.read(entry))
            run, events = export["run"], export["events"]
            result = run["results"]
            rows = {row["bidder_id"]: row for row in result["outcomes"]}
            inputs = scenarios[scenario]
            if (
                mechanism not in MECHANISMS or arm not in ARMS
                or export["schema_version"] != 2 or run["mechanism"] != mechanism
                or run["status"] != "settled" or rows.keys() != set(BIDDERS)
                or run["reserve_price"] != 0 or run["value_max"] != int(inputs["value_max"])
                or [bidder["id"] for bidder in run["bidders"]] != inputs["bidder_order"].split("/")
                or any(bidder["valuation"] != int(inputs[bidder["id"]])
                       or bidder["budget"] != run["value_max"]
                       or rows[bidder["id"]]["valuation"] != bidder["valuation"]
                       for bidder in run["bidders"])
                or result["revenue"] != sum(row["payment"] for row in rows.values())
                or any(row["utility"] != row["valuation"] * row["won"] - row["payment"]
                       for row in rows.values())
                or events[-1]["type"] != "auction_settled"
                or events[-1]["payload"]["results"] != result
                or scenario in outcomes[mechanism, arm]
            ):
                raise ValueError(f"Invalid or incomplete experiment export: {entry}")
            focal = rows[FOCAL]
            outcomes[mechanism, arm][scenario] = (
                focal["utility"], focal["won"], result["revenue"],
            )

    expected_ids = scenarios.keys()
    if len(expected_ids) < 2 or any(
        outcomes[mechanism, arm].keys() != expected_ids for mechanism in MECHANISMS for arm in ARMS
    ):
        raise ValueError("Every mechanism and strategy must contain the same scenarios")
    with (directory / "summary.csv").open("w", newline="") as summary:
        writer = csv.writer(summary)
        writer.writerow([
            "mechanism", "arm", "runs", "mean_focal_utility", "focal_win_rate_percent",
            "mean_seller_revenue", "utility_gain_vs_fixed_80", "gain_95ci_low", "gain_95ci_high",
        ])
        for mechanism in MECHANISMS:
            baseline = outcomes[mechanism, "fixed_80"]
            for arm in ARMS:
                rows = outcomes[mechanism, arm]
                utility, wins, revenue = zip(*rows.values(), strict=True)
                metrics = [
                    f"{mean(utility):.3f}", f"{100 * mean(wins):.3f}", f"{mean(revenue):.3f}",
                ]
                gains = []
                if arm != "all_equilibrium":
                    changes = [row[0] - baseline[key][0] for key, row in rows.items()]
                    effect = mean(changes)
                    half_width = 1.96 * stdev(changes) / sqrt(len(changes))
                    gains = [f"{x:.3f}" for x in (effect, effect - half_width, effect + half_width)]
                writer.writerow([mechanism, arm, len(rows), *metrics, *(gains or ["", "", ""])])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--samples", type=int, default=1002)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--analyze-only", action="store_true")
    args = parser.parse_args()
    if not args.analyze_only:
        if args.samples < 2 or args.directory.exists():
            parser.error("use at least two samples and a new output directory")
        generate(args.directory, args.samples, args.seed)
    analyze(args.directory)


if __name__ == "__main__":
    main()
