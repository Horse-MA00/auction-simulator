"""Programmed participants receive a filtered observation and return a message."""

from dataclasses import dataclass
from typing import Protocol
from uuid import NAMESPACE_URL, uuid5

from .mechanisms import mechanism_for
from .models import SIGNAL_STRATEGIES, STRATEGIES, Message
from .strategy import robust_bid


@dataclass(frozen=True)
class Observation:
    session_id: str
    round: int
    phase: str
    item_name: str
    reserve_price: int
    actor: str
    # Public auction format, so a strategy can adapt to the payment rule.
    mechanism: str = "first_price_sealed_bid"
    valuation: int | None = None
    budget: int | None = None
    all_responded: bool = False
    strategy: str = "fixed_80"
    bidder_count: int = 2
    position: int = 0
    value_max: int | None = None
    max_price: int | None = None
    signal: int | None = None
    bundle_values: tuple[tuple[tuple[str, ...], int], ...] = ()
    current_price: int | None = None
    minimum_bid: int | None = None
    active_bidders: tuple[str, ...] = ()
    leader_id: str | None = None
    public_history: tuple[tuple[str, int], ...] = ()
    control_action: str | None = None


class Agent(Protocol):
    def act(self, observation: Observation) -> Message: ...


def observe(state: dict, actor: str) -> Observation:
    """Expose only the actor's private data and mechanism-authorized public state."""
    bidders = state["bidders"]
    position, own = next(
        ((i, b) for i, b in enumerate(bidders) if b["id"] == actor), (0, None)
    )
    mechanism = state.get("mechanism", "first_price_sealed_bid")
    allowed = (
        SIGNAL_STRATEGIES if state.get("value_model") == "common_value_average"
        else STRATEGIES[mechanism]
    )
    return Observation(
        session_id=state["id"],
        round=state["round"],
        phase=state["status"],
        item_name=state["item_name"],
        reserve_price=state["reserve_price"],
        actor=actor,
        mechanism=mechanism,
        valuation=own["valuation"] if own else None,
        budget=own["budget"] if own else None,
        all_responded=actor == "auctioneer" and len(state["responded"]) == len(bidders),
        strategy=(own.get("strategy") or allowed[0]) if own else allowed[0],
        bidder_count=len(bidders),
        position=position,
        value_max=state.get("value_max"),
        max_price=state.get("max_price"),
        signal=own.get("signal") if own else None,
        bundle_values=tuple(
            (tuple(entry["item_ids"]), entry["amount"])
            for entry in ((own.get("bundle_values") or ()) if own else ())
        ),
        **mechanism_for(state).observe_fields(state, actor),
    )


def make_message(observation: Observation, kind: str, payload: dict) -> Message:
    identity = f"{observation.session_id}:{observation.round}:{observation.actor}:{kind}"
    return Message(
        message_id=str(uuid5(NAMESPACE_URL, identity)),
        session_id=observation.session_id,
        sender=observation.actor,
        round=observation.round,
        type=kind,
        payload=payload,
    )


class FixedFractionBidder:
    def act(self, observation: Observation) -> Message:
        if observation.valuation is None or observation.budget is None:
            raise ValueError("Bidder requires its own valuation and budget")
        amount = observation.valuation * 4 // 5
        if amount > observation.budget:
            return make_message(observation, "abstain", {"reason": "insufficient_budget"})
        return make_message(observation, "bid", {"amount": amount})


class ScriptedBidder:
    """Select a bidder's programmed action using only its observation."""

    def act(self, obs: Observation) -> Message:
        if obs.valuation is None or obs.budget is None:
            raise ValueError("Bidder requires its own valuation and budget")
        if obs.mechanism == "xor_combinatorial":
            offers = [
                {"item_ids": list(items), "amount": value * 4 // 5}
                if obs.strategy == "bundle_80" else {"item_ids": list(items), "amount": value}
                for items, value in obs.bundle_values
            ]
            affordable = [offer for offer in offers if offer["amount"] <= obs.budget]
            if affordable:
                return make_message(obs, "package_bids", {"bids": affordable})
            return make_message(obs, "abstain", {"reason": "no_affordable_package"})
        if obs.current_price is not None:
            return self.open_action(obs, obs.valuation, obs.budget)
        if obs.strategy == "fixed_80":
            return FixedFractionBidder().act(obs)
        amount = self.sealed_amount(obs, obs.valuation, obs.budget)
        if amount is None:
            return make_message(obs, "abstain", {"reason": "no_profitable_bid"})
        return make_message(obs, "bid", {"amount": amount})

    @staticmethod
    def sealed_amount(obs: Observation, value: int, budget: int) -> int | None:
        if obs.strategy == "truthful" or obs.mechanism == "second_price_sealed_bid":
            return min(value, budget)
        if obs.value_max is None:
            raise ValueError("This strategy requires a public valuation bound")
        n = obs.bidder_count
        if obs.strategy == "robust":
            return robust_bid(value, budget, obs.reserve_price, obs.value_max, n, obs.position)
        if obs.mechanism == "all_pay_sealed_bid":
            return (n - 1) * value**n // (n * obs.value_max ** (n - 1))
        return (n - 1) * value // n

    @staticmethod
    def open_action(obs: Observation, value: int, budget: int) -> Message:
        assert obs.current_price is not None
        cap = min(value, budget)
        if obs.mechanism == "english_auction":
            assert obs.minimum_bid is not None and obs.max_price is not None
            if obs.minimum_bid <= min(cap, obs.max_price):
                return make_message(obs, "bid", {"amount": obs.minimum_bid})
            return make_message(obs, "pass", {})
        if obs.mechanism == "dutch_auction":
            if obs.strategy == "equilibrium":
                cap = min(budget, value * (obs.bidder_count - 1) // obs.bidder_count)
            return make_message(obs, "accept" if obs.current_price <= cap else "wait", {})
        stay = obs.current_price <= cap
        if obs.strategy in SIGNAL_STRATEGIES:
            assert obs.signal is not None
            if obs.strategy == "signal_fixed":
                stay = 6 * obs.current_price < 5 * obs.signal
            elif obs.public_history:
                stay = 3 * obs.current_price < 2 * obs.signal + obs.public_history[0][1]
            else:
                stay = obs.current_price < obs.signal
            stay = stay and obs.current_price <= budget
        return make_message(obs, "stay" if stay else "drop_out", {})


class ScriptedAuctioneer:
    def act(self, observation: Observation) -> Message:
        if observation.control_action is not None:
            return make_message(observation, observation.control_action, {})
        if observation.phase == "created":
            return make_message(observation, "open", {})
        if observation.phase == "collecting" and observation.all_responded:
            return make_message(observation, "close", {})
        if observation.phase == "closed":
            return make_message(observation, "settle", {})
        raise ValueError("Auctioneer is not scheduled to act")
