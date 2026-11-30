"""Ten second-price auctions with one shared budget and a publicly announced price prior."""

from functools import cache
from random import Random
from typing import Literal, get_args

from .errors import InvalidAction

INITIAL_BUDGET = 500
VALUES = (75, 90, 70, 80, 65, 90, 75, 80, 80, 120)
KNOWN_PRICES = (40, 60, 45, 55, 35, 65, 50, 50, 50)
ROUNDS = len(VALUES)
TARGET_SPEND = INITIAL_BUDGET // ROUNDS
LowPriceChance = Literal[40, 50, 60, 70, 80]
LOW_PRICE_CHANCES = get_args(LowPriceChance)


def _price_distribution(round_number: int, chance: int) -> tuple[tuple[int, int], ...]:
    if round_number == ROUNDS:
        return ((70, chance), (110, 100 - chance))
    return ((KNOWN_PRICES[round_number - 1], 100),)


def _fixed_bid(valuation: int, balance: int) -> int | None:
    amount = valuation * 4 // 5
    return amount if amount <= balance else None


def start(policy: str, chance: int, seed: int, checkpoint: bool) -> dict:
    """Create a campaign or reconstruct the common first eight rounds under Fixed 80%."""
    if not isinstance(policy, str) or not policy.strip():
        raise ValueError("A policy name is required")
    if type(chance) is not int or chance not in LOW_PRICE_CHANCES:
        raise ValueError("The low-price chance must be 40, 50, 60, 70 or 80 percent")
    if type(seed) is not int or not 0 <= seed < 2**31:
        raise ValueError("Seed must be an integer from zero through 2^31 - 1")
    if type(checkpoint) is not bool:
        raise ValueError("Checkpoint must be a boolean")
    state = {
        "policy": policy,
        "chance": chance,
        "seed": seed,
        "checkpoint": checkpoint,
        "round": 1,
        "balance": INITIAL_BUDGET,
        "total_utility": 0,
        "pacing_lambda": 0.0,
        "history": [],
    }
    if checkpoint:
        for valuation in VALUES[:8]:
            state = advance(state, _fixed_bid(valuation, state["balance"]))
    return state


def observe(state: dict) -> dict:
    """Project only the focal bidder's ledger, rules and forecast, excluding the draw seed."""
    current = state["round"]
    forecast = [
        {
            "round": stage,
            "valuation": VALUES[stage - 1],
            "highest_rival_bid_distribution": [
                {"amount": amount, "probability_pct": percent}
                for amount, percent in _price_distribution(stage, state["chance"])
            ],
        }
        for stage in range(current, ROUNDS + 1)
    ]
    return {
        "mechanism": "second_price_sealed_bid",
        "tie_rule": "The rival wins equal bids.",
        "payment_rule": "A win costs the highest rival bid. A loss or abstention costs zero.",
        "objective": "Maximize total realized utility over ten rounds. Unspent credits "
                     "have no terminal value.",
        "rival_rule": "One scripted rival has 1000 starting credits and follows the "
                      "announced bid distribution independently of the focal bidder.",
        "total_rounds": ROUNDS,
        "initial_budget": INITIAL_BUDGET,
        "round": current,
        "rounds_remaining": len(forecast),
        "valuation": forecast[0]["valuation"] if forecast else None,
        "balance": state["balance"],
        "total_utility": state["total_utility"],
        "history": [row.copy() for row in state["history"]],
        "chance": state["chance"],
        "forecast": forecast,
    }


@cache
def _optimal(round_number: int, balance: int, chance: int) -> tuple[int, int | None]:
    """Bellman value in hundredths of a credit and an optimal feasible bid."""
    value = VALUES[round_number - 1]
    if round_number == ROUNDS:
        bid = min(value, balance)
        expected = sum(
            percent * (value - price)
            for price, percent in _price_distribution(round_number, chance)
            if bid > price
        )
        return expected, bid

    # Before the final round the announced price is certain. Every winning bid pays it.
    price = KNOWN_PRICES[round_number - 1]
    skip, _ = _optimal(round_number + 1, balance, chance)
    if balance > price:
        continuation, _ = _optimal(round_number + 1, balance - price, chance)
        buy = (value - price) * 100 + continuation
        if buy > skip:
            return buy, price + 1
    return skip, None


def programmed_bid(state: dict) -> int | None:
    """Decide from public priors and the observed ledger, without reading the seed."""
    stage = state["round"]
    if stage > ROUNDS:
        raise InvalidAction("The campaign is complete")
    value, balance = VALUES[stage - 1], state["balance"]
    if state["policy"] == "fixed_80":
        return _fixed_bid(value, balance)
    if state["policy"] == "pacing":
        # Lambda is a nonnegative spend multiplier stored to two decimal places.
        lambda_cents = round(100 * state["pacing_lambda"])
        return min(balance, 100 * value // (100 + lambda_cents))
    if state["policy"] == "dp":
        return _optimal(stage, balance, state["chance"])[1]
    raise ValueError("This policy requires an external decision")


def advance(state: dict, bid: int | None) -> dict:
    """Settle one focal action and return an independent campaign snapshot."""
    stage = state["round"]
    if stage > ROUNDS:
        raise InvalidAction("The campaign is complete")
    if bid is not None and (type(bid) is not int or not 0 <= bid <= state["balance"]):
        raise InvalidAction("A bid must be an integer from zero through the remaining balance")

    if stage == ROUNDS:
        price = 70 if Random(state["seed"]).randrange(100) < state["chance"] else 110
    else:
        price = KNOWN_PRICES[stage - 1]
    value = VALUES[stage - 1]
    won = bid is not None and bid > price
    payment = price if won else 0
    utility = value - price if won else 0
    balance = state["balance"] - payment
    row = {
        "round": stage,
        "valuation": value,
        "bid": bid,
        "highest_rival_bid": price,
        "won": won,
        "payment": payment,
        "utility": utility,
        "balance_after": balance,
        "inherited": state["checkpoint"] and stage <= 8,
    }
    # Projected dual update with a constant target of 50 and learning rate 0.5:
    # lambda' = max(0, lambda + 0.5 * (payment - target) / target).
    lambda_cents = max(0, round(100 * state["pacing_lambda"]) + payment - TARGET_SPEND)
    return {
        **state,
        "round": stage + 1,
        "balance": balance,
        "total_utility": state["total_utility"] + utility,
        "pacing_lambda": lambda_cents / 100,
        "history": [*(item.copy() for item in state["history"]), row],
    }
