import json
from itertools import product

import pytest

from backend.auction_sim.combinatorial import winning_packages
from experiments import xor_study as study


def action(*offers):
    return {
        "type": "package_bids",
        "payload": {"bids": [{"item_ids": list(items), "amount": bid} for items, bid in offers]},
    }


@pytest.mark.parametrize(
    ("index", "items", "payment", "utility", "revenue"),
    [
        (0, "ab", 28, 18, 28),
        (1, "a", 4, 16, 38),
        (2, "a", 9, 15, 36),
        (3, "b", 18, 14, 38),
        (4, "", 0, 0, 41),
    ],
)
def test_oracle_best_response_settles_as_expected(index, items, payment, utility, revenue):
    oracle = study.theory(study.CASES[index])
    result = study.run_episode(study.MECHANISM, index, lambda _: oracle["optimal_action"])
    assert result["allocated_items"] == list(items)
    assert result["won"] == bool(items)
    assert result["payment"] == payment
    assert result["utility"] == result["optimal_utility"] == utility
    assert result["revenue"] == revenue
    assert result["best_response_gap"] == 0


def test_score_uses_realized_utility_and_retains_the_submitted_menu():
    # Both offers win against the rivals individually. With both, the seller accepts A
    # for 8, since the flexible rival switches to B at 21 instead of being displaced.
    offers = action(("a", 8), ("ab", 27))
    result = study.run_episode(study.MECHANISM, 1, lambda _: offers)
    assert result["action"] == result["trace"][0]["action"] == offers
    assert result["bids"] == offers["payload"]["bids"]
    assert result["allocated_items"] == ["a"]
    assert result["payment"] == 8
    assert result["utility"] == 12
    assert result["best_response_gap"] == 4


def test_losing_alternative_matches_abstention_and_overbidding_loses_utility():
    tied = study.run_episode(study.MECHANISM, 4, lambda _: action(("b", 12)))
    overbid = study.run_episode(study.MECHANISM, 4, lambda _: action(("b", 15)))
    assert tied["won"] is False and tied["best_response_gap"] == 0
    assert overbid["won"] is True and overbid["utility"] == -3
    assert overbid["best_response_gap"] == 3


def test_one_prompt_per_case_without_oracle_leakage_and_invalid_action_rejected():
    prompts = []

    def invalid(prompt):
        prompts.append(json.loads(json.dumps(prompt)))
        return action(("a", 41))

    for _ in range(2):
        with pytest.raises(ValueError, match="budget"):
            study.run_episode(study.MECHANISM, 0, invalid)
    assert len(prompts) == 2 and prompts[0] == prompts[1]
    prompt = prompts[0]
    assert set(prompt) == {
        "mechanism", "rules", "scenario", "observation", "legal_actions", "response_format",
    }
    assert set(prompt["scenario"]) == {
        "item_order", "bidder_order", "package_reserve", "rival_policy", "rival_menus",
    }
    assert set(prompt["observation"]) == {"actor", "budget", "exact_package_values"}
    assert prompt["observation"]["budget"] == 40
    assert "focal" not in prompt["scenario"]["rival_menus"]


def test_single_package_oracle_matches_exhaustive_legal_menus_on_small_budget():
    # This toy auction checks the reduction on *every* XOR menu, including zero-priced
    # offers, rival fallback, and ties with bidders before and after the focal bidder.
    rivals = {"r1": action(("a", 3), ("b", 2))["payload"]["bids"],
              "r2": action(("b", 2))["payload"]["bids"]}
    values = {"a": 6, "b": 7, "ab": 8}
    config = study._case(
        "ab", 1, study._seat("r1", 5, ("a", 3), ("b", 2)),
        study._seat("focal", 5, *values.items()), study._seat("r2", 5, ("b", 2)),
    )
    best = 0
    for prices in product((None, *range(6)), repeat=3):
        menu = [
            {"item_ids": list(items), "amount": bid}
            for items, bid in zip(values, prices, strict=True) if bid is not None
        ]
        chosen = winning_packages(["a", "b"], ["r1", "focal", "r2"], {**rivals, "focal": menu}, 1)
        if "focal" in chosen:
            award = chosen["focal"]
            best = max(best, values["".join(award["item_ids"])] - award["amount"])
    assert study.theory(config)["optimal_utility"] == best == 5
