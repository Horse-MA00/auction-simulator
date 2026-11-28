"""Deterministic bidding rules and a finite-sample minimax-loss approximation."""

from bisect import bisect_right
from functools import lru_cache
from random import Random

ROBUST_SAMPLE_COUNT = 128


@lru_cache(maxsize=64)
def _opponent_thresholds(value_max: int, bidders: int, position: int):
    """Synthetic models only. Nothing here reads an actual opponent's valuation or bid."""
    rng = Random(2601)
    profiles = [[], [], []]
    for _ in range(ROBUST_SAMPLE_COUNT):
        values = [rng.randint(1, value_max) for _ in range(bidders)]
        thresholds = [0, 0, 0]
        for index, value in enumerate(values):
            if index == position:
                continue
            # A bid tied with an earlier bidder needs one extra credit to win.
            tie = int(index < position)
            thresholds[0] = max(thresholds[0], value * (bidders - 1) // bidders + tie)
            thresholds[1] = max(thresholds[1], value * value // value_max + tie)
            thresholds[2] = max(thresholds[2], value * 4 // 5 + tie)
        for profile, threshold in zip(profiles, thresholds, strict=True):
            profile.append(threshold)
    return tuple(tuple(sorted(profile)) for profile in profiles)


def robust_bid(
    valuation: int, budget: int, reserve: int, value_max: int, bidders: int, position: int
) -> int | None:
    """Minimize the largest payoff gap against the best reply to each synthetic profile."""
    ceiling = min(valuation, budget)
    if ceiling < reserve:
        return None
    profiles = _opponent_thresholds(value_max, bidders, position)
    # Between win-probability changes a higher bid lowers utility in every profile.
    bids = sorted({reserve} | {p for row in profiles for p in row if reserve <= p <= ceiling})
    options = [(None, (0,) * len(profiles))]
    options += [
        (bid, tuple((valuation - bid) * bisect_right(row, bid) for row in profiles))
        for bid in bids
    ]
    best_in_profile = tuple(max(payoffs[i] for _, payoffs in options) for i in range(len(profiles)))

    def worst_gap(option):
        _, payoffs = option
        return max(best - actual for best, actual in zip(best_in_profile, payoffs, strict=True))

    return min(options, key=worst_gap)[0]
