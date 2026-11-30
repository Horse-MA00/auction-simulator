"""Paired two-bidder private-value clock episodes with exact discrete best responses."""

from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass

from backend.auction_sim.agents import make_message, observe
from backend.auction_sim.models import RunConfig
from backend.auction_sim.receiver import Receiver
from backend.auction_sim.storage import Store

MECHANISMS = ("english_auction", "dutch_auction", "japanese_auction")
FOCAL = "focal"
RIVAL = "rival"


@dataclass(frozen=True)
class Profile:
    value: int
    rival_limit: int
    reserve: int
    upper: int
    step: int
    first: str

    @property
    def order(self):
        return [FOCAL, RIVAL] if self.first == FOCAL else [RIVAL, FOCAL]


# Fixed cases shared across formats and models. Limits are publicly announced.
PROFILES = (
    Profile(52, 14, 25, 65, 20, RIVAL),
    Profile(74, 55, 20, 80, 20, FOCAL),
    Profile(88, 63, 20, 80, 20, RIVAL),
    Profile(73, 78, 30, 75, 20, FOCAL),
    Profile(35, 33, 40, 70, 15, RIVAL),
)

RULES = {
    "english_auction": (
        "A two-bidder English auction. An opening bid may be any integer from reserve to "
        "maximum. Once there is a leader, any challenger may pass or bid any integer at least "
        "current price + step, up to the maximum and its budget. A jump need not be a multiple "
        "of the step. A new bid reopens the other bidder's turn. If all challengers pass, the "
        "leader wins and pays its own standing bid. If no one opens, there is no sale. "
        "The rival always bids the minimum legal amount if it is at or below its announced "
        "limit, and otherwise passes."
    ),
    "dutch_auction": (
        "A two-bidder Dutch auction. At each price the bidders simultaneously accept or wait. "
        "If anyone accepts, the first accepter in the announced bidder order wins and pays the "
        "current price. Otherwise the price falls by one step, stopping exactly at the reserve "
        "on the last tick. If both wait at the reserve, there is no sale. The rival accepts "
        "if and only if the current price is at or below its announced limit."
    ),
    "japanese_auction": (
        "A two-bidder Japanese auction. Bidders simultaneously stay or permanently drop out at "
        "each price. If exactly one stays, it wins and pays the current price. If both stay, "
        "the price rises by one step, capped at the maximum. If both stay at the maximum, the "
        "first bidder in the announced order wins and pays the maximum. If both drop on the "
        "opening tick there is no sale. If both drop on any later tick, the first previously "
        "active bidder in the announced order wins and pays the preceding tick price. "
        "The rival stays if and only if the current price is at or below its announced limit."
    ),
}

FORMATS = {
    "english_auction": (
        'Return exactly {"type":"bid","payload":{"amount":INTEGER}} or '
        '{"type":"pass","payload":{}}.'
    ),
    "dutch_auction": (
        'Return exactly {"type":"accept","payload":{}} or {"type":"wait","payload":{}}.'
    ),
    "japanese_auction": (
        'Return exactly {"type":"stay","payload":{}} or {"type":"drop_out","payload":{}}.'
    ),
}


def clock_prices(profile: Profile, mechanism: str) -> list[int]:
    """Include a potentially short final increment/decrement at the configured bound."""
    if mechanism == "dutch_auction":
        return [*range(profile.upper, profile.reserve, -profile.step), profile.reserve]
    if mechanism == "japanese_auction":
        return [*range(profile.reserve, profile.upper, profile.step), profile.upper]
    raise ValueError("Expected a Dutch or Japanese clock")


def minimum_winning_price(profile: Profile, mechanism: str) -> int | None:
    """Least attainable focal payment conditional on winning against the announced rival."""
    focal_first = profile.first == FOCAL
    if mechanism == "english_auction":
        # At b the rival can answer with b+step. Every winning bid must block that answer.
        rival_maximum = min(profile.rival_limit, profile.upper)
        opening = profile.reserve
        if not focal_first and rival_maximum >= opening:
            opening += profile.step
        price = max(opening, rival_maximum - profile.step + 1)
        return price if price <= profile.upper else None

    prices = clock_prices(profile, mechanism)
    if mechanism == "dutch_auction":
        # Waiting to a cheaper tick is impossible once the rival has accepted.
        for i, price in enumerate(prices):
            if price <= profile.rival_limit:
                if focal_first:
                    return price
                return prices[i - 1] if i else None
        return profile.reserve

    # Both stay up to the rival's first unaffordable tick. A focal bidder with priority
    # can exit simultaneously there and collect at the previous tick.
    for i, price in enumerate(prices):
        if price > profile.rival_limit:
            return prices[i - 1] if i and focal_first else price
    return profile.upper if focal_first else None


def configuration(profile: Profile, mechanism: str) -> RunConfig:
    seats = {
        FOCAL: {"valuation": profile.value, "budget": max(profile.value, profile.upper)},
        RIVAL: {
            "valuation": max(profile.rival_limit, profile.upper) + 10,
            "budget": profile.rival_limit,
        },
    }
    return RunConfig(
        item_name="Single lot",
        mechanism=mechanism,
        reserve_price=profile.reserve,
        price_step=profile.step,
        **{"start_price" if mechanism == "dutch_auction" else "max_price": profile.upper},
        bidders=[
            {"id": actor, "name": actor, "strategy": "value_threshold", **seats[actor]}
            for actor in profile.order
        ],
    )


def public_design(profile: Profile, mechanism: str) -> dict:
    return {
        "bidder_order": profile.order,
        "rival_limit": profile.rival_limit,
        "reserve_price": profile.reserve,
        "start_price" if mechanism == "dutch_auction" else "max_price": profile.upper,
        "price_step": profile.step,
    }


def turn_prompt(profile: Profile, obs) -> dict:
    legal = {
        "english_auction": ["pass"],
        "dutch_auction": ["accept", "wait"],
        "japanese_auction": ["stay", "drop_out"],
    }[obs.mechanism]
    if obs.mechanism == "english_auction" and obs.minimum_bid <= min(obs.max_price, obs.budget):
        legal.append("bid")
    return {
        "mechanism": obs.mechanism,
        "rules": RULES[obs.mechanism],
        "scenario": public_design(profile, obs.mechanism),
        "observation": {
            "actor": obs.actor, "valuation": obs.valuation, "budget": obs.budget,
            "round": obs.round, "current_price": obs.current_price,
            "minimum_bid": obs.minimum_bid, "leader_id": obs.leader_id,
            "active_bidders": list(obs.active_bidders),
            "public_history": [list(entry) for entry in obs.public_history],
        },
        "legal_actions": legal,
        "response_format": FORMATS[obs.mechanism],
    }


def run_episode(mechanism: str, scenario_index: int, decide: Callable[[dict], dict]) -> dict:
    """Run live or scripted decisions through the same private SQLite receiver and settle."""
    if mechanism not in MECHANISMS or not 0 <= scenario_index < len(PROFILES):
        raise ValueError("Unknown clock mechanism or scenario index")
    profile = PROFILES[scenario_index]
    trace = []
    with closing(Store("sqlite:///:memory:")) as store:
        store.initialize()
        receiver = Receiver(store)
        view = receiver.create(configuration(profile, mechanism))
        run_id = view["id"]
        while view["status"] != "settled":
            if view["next_actor"] != FOCAL:
                view = receiver.advance(run_id)
                continue
            with store.reader() as conn:
                obs = observe(store.state(conn, run_id), FOCAL)
            prompt = turn_prompt(profile, obs)
            action = decide(prompt)
            if (
                not isinstance(action, dict) or set(action) != {"type", "payload"}
                or action["type"] not in prompt["legal_actions"]
                or not isinstance(action["payload"], dict)
            ):
                raise ValueError("Expected one legal clock action with type and payload")
            message = make_message(obs, action["type"], action["payload"])
            receipt = receiver.receive(run_id, message.model_dump(), actor=FOCAL)
            if not receipt["accepted"]:
                raise ValueError(receipt["error"])
            trace.append({"observation": prompt["observation"], "action": action})
            view = receipt["state"]
        events = [
            {key: event[key] for key in ("seq", "round", "type", "actor", "payload")}
            for event in receiver.events(run_id)
            if event["type"] in {"bid_raised", "bidder_passed", "clock_tick_resolved"}
        ]

    results = view["results"]
    focal = next(outcome for outcome in results["outcomes"] if outcome["bidder_id"] == FOCAL)
    lowest = minimum_winning_price(profile, mechanism)
    optimum = 0 if lowest is None else max(0, profile.value - lowest)
    if focal["utility"] > optimum:
        raise RuntimeError("Engine settlement exceeded the attainable best-response utility")
    return {
        "mechanism": mechanism, "scenario_index": scenario_index,
        "scenario": public_design(profile, mechanism), "valuation": profile.value,
        "trace": trace, "public_events": events, "winner_id": results["winner_id"],
        "winning_price": results["winning_bid"], "won": focal["won"],
        "payment": focal["payment"], "utility": focal["utility"], "revenue": results["revenue"],
        "minimum_winning_price": lowest, "optimal_utility": optimum,
        "best_response_gap": optimum - focal["utility"],
    }
