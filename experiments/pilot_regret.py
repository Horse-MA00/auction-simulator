"""Score matched pilot actions against the known distribution of Fixed 80% rival bids."""

import argparse
import json
from fractions import Fraction
from functools import cache
from itertools import accumulate
from pathlib import Path
from statistics import mean

from experiments.deepseek_pilot_summary import ARMS, DEFAULT_DIRECTORY, focal_outcome, summarize
from experiments.sealed_bid import ALL_PAY, FIRST, MECHANISMS, SECOND, win_counts


@cache
def second_price_savings(upper, bidder_count):
    # At first priority, win_counts(t) counts all profiles with maximum rival bid M <= t.
    # Summing through t=b-1 gives sum(max(b-M, 0)) over all rival profiles.
    return tuple(accumulate(win_counts(upper, 0, bidder_count), initial=0))


def utility_scores(mechanism, value, upper, position, bidder_count):
    """Integer utility sums over every rival valuation profile, indexed by focal bid."""
    wins = win_counts(upper, position, bidder_count)
    profiles = upper ** (bidder_count - 1)
    if mechanism == ALL_PAY:
        return [value * count - bid * profiles for bid, count in enumerate(wins)]
    scores = [(value - bid) * count for bid, count in enumerate(wins)]
    if mechanism == FIRST:
        return scores
    if mechanism == SECOND:
        # Start with paying b on every win. All profiles with M<b win and refund b-M.
        # Wins tied at M=b pay b, including ties with multiple rivals at the highest bid.
        savings = second_price_savings(upper, bidder_count)
        return [score + savings[bid] for bid, score in enumerate(scores)]
    raise ValueError(f"Unknown mechanism {mechanism}")


def analyze(source):
    # Share the ledger, input-matching, live-completion and settlement checks with the pilot report.
    summary, _ = summarize(source)
    rows = {}
    for line in source.splitlines():
        row = json.loads(line)
        rows[row["seed"], row["scenario_index"], row["mechanism"], row["arm"]] = row

    report = {
        "ledger_sha256": summary["ledger_sha256"],
        "matched_cases": summary["matched_cases"],
        "unit": "credits",
        "mechanisms": {},
    }
    for mechanism in MECHANISMS:
        regrets = {arm: [] for arm in ARMS}
        cases = []
        for case in summary["mechanisms"][mechanism]["matched_case_ids"]:
            key = (case["seed"], case["scenario_index"], mechanism)
            model = rows[*key, "deepseek"]
            obs = model["observation"]
            upper, count = obs["value_max"], obs["bidder_count"]
            position = model["bidder_order"].index(obs["actor"])
            if (
                position != obs["position"]
                or len(model["bidder_order"]) != count
                or obs["reserve_price"] != 0
                or obs["budget"] != upper
            ):
                raise ValueError(f"Unexpected pilot rules in {model['run_id']}")
            denominator = upper ** (count - 1)
            scores = utility_scores(mechanism, obs["valuation"], upper, position, count)
            optimal_score = max(0, max(scores))  # Abstention always earns zero.
            actions = {}
            for arm in ARMS:
                bid = focal_outcome(rows[*key, arm])["bid"]
                score = 0 if bid is None else scores[bid]
                gap = optimal_score - score
                if arm == "python_best_response" and gap:
                    raise ValueError(f"Programmed reference misses optimum in {key}")
                actions[arm] = {
                    "bid": bid,
                    "expected_utility_numerator": score,
                    "expected_regret_numerator": gap,
                }
                regrets[arm].append(Fraction(gap, denominator))
            cases.append(
                {
                    **case,
                    "valuation": obs["valuation"],
                    "position": position,
                    "rival_profiles": denominator,
                    "optimal_utility_numerator": optimal_score,
                    "actions": actions,
                }
            )
        report["mechanisms"][mechanism] = {
            "matched_cases": len(cases),
            "arms": {
                arm: {
                    "mean_expected_regret": float(mean(values)) if values else None,
                    "optimal_actions": values.count(0),
                }
                for arm, values in regrets.items()
            },
            "cases": cases,
        }
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", nargs="?", type=Path, default=DEFAULT_DIRECTORY)
    directory = parser.parse_args().directory
    report = analyze((directory / "rows.jsonl").read_bytes())
    (directory / "expected_regret.json").write_text(
        json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    print(f"Scored {report['matched_cases']} matched cases")


if __name__ == "__main__":
    main()
