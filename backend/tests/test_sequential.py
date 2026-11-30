from copy import deepcopy
from itertools import product

import pytest

from backend.auction_sim.errors import InvalidAction
from backend.auction_sim.sequential import advance, observe, programmed_bid, start


def play(state):
    while state["round"] <= 10:
        state = advance(state, programmed_bid(state))
    return state


@pytest.mark.parametrize("chance", [40, 50, 60, 70, 80])
def test_checkpoint_has_matched_prefix_and_inherited_pacing(chance):
    full = start("fixed_80", chance, 10, False)
    for _ in range(8):
        full = advance(full, programmed_bid(full))
    for policy in ("fixed_80", "pacing", "dp", "deepseek"):
        state = start(policy, chance, 100, True)
        assert state["history"] == [dict(row, inherited=True) for row in full["history"]]
        assert state["round"] == 9
        assert state["balance"] == 100
        assert state["total_utility"] == full["total_utility"] == 225
        assert state["pacing_lambda"] == full["pacing_lambda"] == 0.15


@pytest.mark.parametrize("bid", [None, 0, 50, 51, 100])
def test_auction_rules_and_pure_settlement(bid):
    state = start("deepseek", 80, 10, True)
    before = deepcopy(state)
    after = advance(state, bid)
    assert state == before
    assert advance(state, bid) == after
    won = bid is not None and bid > 50
    payment = 50 if won else 0
    assert after["history"][-1] == {
        "round": 9, "valuation": 80, "bid": bid, "highest_rival_bid": 50,
        "won": won, "payment": payment, "utility": 30 if won else 0,
        "balance_after": 100 - payment, "inherited": False,
    }
    assert after["balance"] == 100 - payment
    assert after["total_utility"] == 225 + (30 if won else 0)
    after["history"][0]["bid"] = 0
    assert state == before


@pytest.mark.parametrize("bid", [-1, 101, 10.5, True, "51"])
def test_invalid_bid_preserves_the_turn(bid):
    state = start("dp", 80, 0, True)
    before = deepcopy(state)
    with pytest.raises(InvalidAction):
        advance(state, bid)
    assert state == before


@pytest.mark.parametrize(
    ("chance", "bid"), [(40, 51), (50, 51), (60, None), (70, None), (80, None)]
)
def test_round_nine_dp_changes_with_opportunity_cost(chance, bid):
    state = start("dp", chance, 0, True)
    assert programmed_bid(state) == bid
    state = advance(state, bid)
    assert programmed_bid(state) == min(120, state["balance"])


@pytest.mark.parametrize("policy", ["dp", "pacing", "fixed_80"])
def test_seed_and_realized_price_are_absent_before_settlement(policy):
    # Seed 1 realizes the 70-credit price, seed 19 the 110-credit price.
    low = start(policy, 80, 1, True)
    high = start(policy, 80, 19, True)
    while low["round"] <= 10:
        assert observe(low) == observe(high)
        assert programmed_bid(low) == programmed_bid(high)
        low = advance(low, None)
        high = advance(high, None)
    assert low["history"][-1]["highest_rival_bid"] == 70
    assert high["history"][-1]["highest_rival_bid"] == 110
    assert "seed" not in observe(low)
    assert observe(low)["valuation"] is None
    assert observe(low)["forecast"] == []
    with pytest.raises(InvalidAction):
        advance(low, None)


def test_observation_gives_model_the_same_announced_law_and_ledger():
    state = start("deepseek", 40, 10, True)
    obs = observe(state)
    assert obs["valuation"] == 80
    assert obs["rounds_remaining"] == 2
    assert obs["forecast"] == [
        {"round": 9, "valuation": 80,
         "highest_rival_bid_distribution": [{"amount": 50, "probability_pct": 100}]},
        {"round": 10, "valuation": 120, "highest_rival_bid_distribution": [
            {"amount": 70, "probability_pct": 40}, {"amount": 110, "probability_pct": 60},
        ]},
    ]
    obs["history"][0]["bid"] = -100
    assert state["history"][0]["bid"] == 60


def test_fixed_and_pacing_use_their_own_budget_rules():
    fixed = start("fixed_80", 40, 1, True)
    assert programmed_bid(fixed) == 64
    assert programmed_bid(advance(fixed, 64)) is None  # Fixed 80% would bid 96 on 50 credits.
    pacing = start("pacing", 40, 1, True)
    assert programmed_bid(pacing) == 69  # floor(80 / 1.15)
    after_win = advance(pacing, 69)
    assert after_win["pacing_lambda"] == 0.15  # 50 credits spent, equal to the target.
    assert programmed_bid(after_win) == 50  # remaining budget caps the bid.
    after_loss = advance(pacing, None)
    assert after_loss["pacing_lambda"] == 0
    assert programmed_bid(after_loss) == 100


@pytest.mark.parametrize("chance", [40, 50, 60, 70, 80])
def test_full_campaign_dp_matches_exhaustive_expected_surplus(chance):
    state = start("dp", chance, 1, False)
    stages = observe(state)["forecast"][:-1]
    # Evaluate all 512 possible win/skip histories before the final price draw.
    expected = []
    for wins in product((False, True), repeat=9):
        surplus = 0
        balance = 500
        for win, stage in zip(wins, stages, strict=True):
            price = stage["highest_rival_bid_distribution"][0]["amount"]
            if win:
                if balance <= price:
                    break
                surplus += stage["valuation"] - price
                balance -= price
        else:
            expected.append(
                100 * surplus + chance * 50 * (balance > 70) + (100 - chance) * 10 * (balance > 110)
            )
    low = play(state)
    high = play(start("dp", chance, 19, False))
    assert low["total_utility"] * chance + high["total_utility"] * (100 - chance) == max(expected)
    for result in (low, high):
        assert result["balance"] == 500 - sum(r["payment"] for r in result["history"])
        assert result["total_utility"] == sum(r["utility"] for r in result["history"])
        assert len(result["history"]) == 10


@pytest.mark.parametrize(("chance", "seed", "checkpoint"), [
    (0, 0, False), (40.0, 0, False), (40, -1, False), (40, 2**31, False), (40, 1, 1),
])
def test_invalid_campaign_inputs(chance, seed, checkpoint):
    with pytest.raises(ValueError):
        start("dp", chance, seed, checkpoint)
