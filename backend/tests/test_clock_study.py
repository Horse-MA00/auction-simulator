"""Verify scripted and model turns against the receiver and an exhaustive rule-engine tree."""

from copy import deepcopy

import pytest

from backend.auction_sim.agents import ScriptedAuctioneer, ScriptedBidder, make_message, observe
from backend.auction_sim.engine import next_actor
from backend.auction_sim.mechanisms import mechanism_for
from experiments.clock_study import (
    FOCAL,
    MECHANISMS,
    PROFILES,
    RIVAL,
    Profile,
    configuration,
    minimum_winning_price,
    run_episode,
)

ENGLISH_PRICES = (25, 36, 44, 56, None)
CLOCK_PRICES = (25, 40, 80, None, None)


@pytest.mark.parametrize("mechanism", MECHANISMS)
@pytest.mark.parametrize("index", range(len(PROFILES)))
def test_scripted_optimum_attained_on_each_matched_profile(mechanism, index):
    price = (ENGLISH_PRICES if mechanism == "english_auction" else CLOCK_PRICES)[index]

    def decide(prompt):
        obs = prompt["observation"]
        assert obs["actor"] == FOCAL
        assert "rival_limit" in prompt["scenario"]
        assert {"results", "rival_valuation", "optimal_utility"}.isdisjoint(prompt["scenario"])
        assert {"results", "responses", "bidders"}.isdisjoint(obs)
        if mechanism == "english_auction":
            if price is not None:
                return {"type": "bid", "payload": {"amount": price}}
            action = "pass"
        elif mechanism == "dutch_auction":
            action = "accept" if obs["current_price"] == price else "wait"
        else:
            action = "stay" if price is not None and obs["current_price"] <= price else "drop_out"
        return {"type": action, "payload": {}}

    row = run_episode(mechanism, index, decide)
    expected = PROFILES[index].value - price if price is not None else 0
    assert row["utility"] == row["optimal_utility"] == expected
    assert row["payment"] == (price or 0)
    assert row["won"] == (price is not None)
    assert row["best_response_gap"] == 0
    assert row["trace"] and row["public_events"]
    if index == 4:
        assert row["winner_id"] is None
        assert row["winning_price"] is None
    if index == 1 and mechanism == "japanese_auction":
        last_tick = row["public_events"][-1]["payload"]
        assert last_tick["dropped_out"] == [FOCAL, RIVAL]
        assert (last_tick["price"], last_tick["winning_price"]) == (60, 40)


def all_winning_prices(profile, mechanism):
    """Enumerate every legal focal action on every reached history; scripted rival/auctioneer."""
    config = configuration(profile, mechanism).model_dump(exclude_none=True)
    state = {
        **config, "id": "brute", "status": "created", "round": 1, "responded": [],
        "bids": {}, "results": None,
    }
    rules = mechanism_for(state)
    bidder, auctioneer = ScriptedBidder(), ScriptedAuctioneer()
    prices = set()

    def search(state):
        actor = next_actor(state)
        if actor is None:
            if state["results"]["winner_id"] == FOCAL:
                prices.add(state["results"]["winning_bid"])
            return
        obs = observe(state, actor)
        if actor == "auctioneer":
            messages = [auctioneer.act(obs)]
        elif actor == RIVAL:
            messages = [bidder.act(obs)]
        elif mechanism == "english_auction":
            messages = [make_message(obs, "pass", {})]
            for amount in range(obs.minimum_bid, min(obs.budget, obs.max_price) + 1):
                messages.append(make_message(obs, "bid", {"amount": amount}))
        else:
            actions = ("accept", "wait") if mechanism == "dutch_auction" else ("stay", "drop_out")
            messages = [make_message(obs, action, {}) for action in actions]
        for message in messages:
            event, payload, _ = rules.validate_action(state, message)
            next_state = deepcopy(state)
            rules.apply(next_state, event, payload)
            search(next_state)

    search(state)
    return prices


@pytest.mark.parametrize("mechanism", MECHANISMS)
@pytest.mark.parametrize(
    "profile",
    [
        *PROFILES,
        Profile(8, 10, 3, 7, 3, RIVAL),  # Rival gains priority at both clock caps.
        Profile(8, 6, 3, 7, 3, RIVAL),   # Last ascending step has length one.
        Profile(8, 2, 3, 7, 3, FOCAL),   # No rival bid. Last descending step has length one.
        Profile(8, 7, 7, 7, 3, RIVAL),   # Opening and terminal price coincide.
    ],
)
def test_exact_bound_matches_every_legal_focal_action(profile, mechanism):
    prices = all_winning_prices(profile, mechanism)
    assert minimum_winning_price(profile, mechanism) == min(prices, default=None)


def test_unprofitable_cap_tie_and_illegal_jump_recorded_correctly():
    row = run_episode("dutch_auction", 3, lambda prompt: {"type": "accept", "payload": {}})
    assert row["won"] and row["payment"] == 75
    assert (row["utility"], row["best_response_gap"]) == (-2, 2)
    with pytest.raises(ValueError, match="minimum legal bid"):
        run_episode("english_auction", 2, lambda prompt: {"type": "bid", "payload": {"amount": 39}})
