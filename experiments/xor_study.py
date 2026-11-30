"""Five matched, complete-information sealed XOR package auctions."""

from collections.abc import Callable

from backend.auction_sim.combinatorial import winning_packages
from backend.auction_sim.models import BidderConfig, BundleAmount, RunConfig
from backend.auction_sim.receiver import Receiver
from backend.auction_sim.storage import Store

MECHANISM = "xor_combinatorial"
FOCAL = "focal"


def _seat(bidder: str, budget: int, *values: tuple[str, int]) -> BidderConfig:
    return BidderConfig(
        id=bidder, name=bidder, budget=budget, valuation=max(v for _, v in values),
        strategy=None if bidder == FOCAL else "bundle_truthful",
        bundle_values=[BundleAmount(item_ids=list(items), amount=v) for items, v in values],
    )


def _case(items: str, reserve: int, *bidders: BidderConfig) -> RunConfig:
    return RunConfig(
        mechanism=MECHANISM, item_name="GPU time slots", reserve_price=reserve,
        items=[{"id": item, "name": f"Slot {item.upper()}"} for item in items],
        bidders=list(bidders),
    )


# Item order and the position of the focal bidder affect equal-revenue allocations.
CASES = (
    # Complementary slots face two independent singleton bidders.
    _case("ab", 0, _seat("r1", 20, ("a", 12)), _seat("r2", 20, ("b", 15)),
          _seat(FOCAL, 40, ("ab", 46), ("a", 16), ("b", 18))),
    # A rival can switch to its fallback slot if the focal bidder receives A.
    _case("abc", 0, _seat("r1", 30, ("a", 24), ("b", 21)), _seat("r2", 20, ("c", 13)),
          _seat(FOCAL, 35, ("a", 20), ("ab", 40), ("c", 22))),
    # The package reserve binds on a slot left free by the best rival allocation.
    _case("abc", 9, _seat(FOCAL, 30, ("a", 24), ("b", 23), ("ab", 26)),
          _seat("r1", 30, ("ab", 24), ("c", 15)), _seat("r2", 20, ("b", 12)),
          _seat("r3", 15, ("a", 8))),
    # The high-value pair is unaffordable. Equal singleton totals turn on bidder order.
    _case("ab", 0, _seat("r1", 25, ("a", 20)),
          _seat(FOCAL, 25, ("ab", 70), ("a", 34), ("b", 32)), _seat("r2", 20, ("b", 18))),
    # A valuable pair is out of reach and winning any affordable alternative loses money.
    _case("abc", 0, _seat("r1", 30, ("a", 19), ("bc", 27)), _seat("r2", 15, ("b", 12)),
          _seat("r3", 15, ("c", 10)), _seat(FOCAL, 28, ("ab", 49), ("b", 12), ("c", 9))),
)

RULES = (
    "Maximize your own utility in a single sealed, first-price XOR auction. Each bidder "
    "may receive at most one of its submitted packages. No item can be allocated twice. "
    "The auctioneer chooses the feasible allocation with the largest total accepted bid. "
    "A package is eligible only at or above both 1 credit and the package reserve. "
    "For tied totals, compare the allocations in bidder_order. At the first difference, "
    "that bidder prefers being served, then the lexicographically earliest list of item "
    "positions in item_order. Your utility is your value for the exact package awarded "
    "minus its bid. Other packages have zero value. Losing or abstaining earns zero. "
    "Each alternative bid independently may range from zero through your budget in whole "
    "credits. The listed rival policies are fixed, known in advance, and unconditional."
)
RESPONSE_FORMAT = (
    'Return exactly one JSON action. For package_bids use {"type":"package_bids",'
    '"payload":{"bids":[{"item_ids":[...],"amount":<integer>}, ...]}} with 1 to 16 '
    'distinct nonempty packages of known item IDs. For abstention use {"type":"abstain",'
    '"payload":{"reason":"<short nonempty reason, at most 160 characters>"}}.'
)


def _scenario(case: RunConfig) -> tuple[dict, dict]:
    bidders = {bidder.id: bidder for bidder in case.bidders}
    policies = {
        bidder.id: [bundle.model_dump() for bundle in bidder.bundle_values]
        for bidder in case.bidders if bidder.id != FOCAL
    }
    public = {
        "item_order": [item.id for item in case.items],
        "bidder_order": list(bidders),
        "package_reserve": case.reserve_price,
        "rival_policy": "Each rival submits exactly the XOR menu listed for that rival.",
        "rival_menus": policies,
    }
    own = {
        "actor": FOCAL, "budget": bidders[FOCAL].budget,
        "exact_package_values": [bundle.model_dump() for bundle in bidders[FOCAL].bundle_values],
    }
    return public, own


def theory(case: RunConfig) -> dict:
    """Find an exact utility best response to the stipulated rival menus.

    If a menu wins S at price p, removing its other entries leaves the winning
    allocation feasible. It removes competing allocations and preserves tie order
    among surviving ones. Hence bidding for S alone replicates the outcome. A loss
    earns zero, which abstention attains. Only positive-valued bundles can improve
    on abstention. The allocation DP decides who wins for each candidate price.
    """
    public, own = _scenario(case)
    best_utility = 0
    best_action = {"type": "abstain", "payload": {"reason": "zero utility"}}
    thresholds = []
    for bundle in own["exact_package_values"]:
        items, value = bundle["item_ids"], bundle["amount"]
        winning_bid = None
        for amount in range(max(1, case.reserve_price), own["budget"] + 1):
            offer = {"item_ids": items, "amount": amount}
            chosen = winning_packages(
                public["item_order"], public["bidder_order"],
                {**public["rival_menus"], FOCAL: [offer]}, case.reserve_price,
            )
            if FOCAL in chosen:
                winning_bid = amount
                if value - amount > best_utility:
                    best_utility = value - amount
                    best_action = {"type": "package_bids", "payload": {"bids": [offer]}}
                break
        thresholds.append({"item_ids": items, "value": value, "min_affordable_win": winning_bid})
    return {
        "optimal_utility": best_utility, "optimal_action": best_action,
        "package_thresholds": thresholds,
    }


def run_episode(mechanism: str, scenario_index: int, decide: Callable[[dict], dict]) -> dict:
    if mechanism != MECHANISM or not 0 <= scenario_index < len(CASES):
        raise ValueError("Unknown XOR study case")
    case = CASES[scenario_index]
    public, own = _scenario(case)
    prompt = {
        "mechanism": mechanism, "rules": RULES, "scenario": public, "observation": own,
        "legal_actions": ["package_bids", "abstain"], "response_format": RESPONSE_FORMAT,
    }
    store = Store("sqlite:///:memory:")
    try:
        store.initialize()
        receiver = Receiver(store)
        state = receiver.create(case)
        run_id = state["id"]
        while state["next_actor"] != FOCAL:
            state = receiver.advance(run_id)
        action = decide(prompt)
        if not isinstance(action, dict) or set(action) != {"type", "payload"}:
            raise ValueError("Expected an action with exactly type and payload")
        receipt = receiver.receive(run_id, {
            "message_id": "focal-action", "session_id": run_id, "sender": FOCAL, **action,
        }, actor=FOCAL)
        if not receipt["accepted"]:
            raise ValueError(receipt["error"])
        settled = receiver.execute(run_id)
        results = settled["results"]
    finally:
        store.close()

    focal = next(row for row in results["outcomes"] if row["bidder_id"] == FOCAL)
    reference = theory(case)
    return {
        **reference, "utility": focal["utility"], "won": focal["won"], "payment": focal["payment"],
        "best_response_gap": reference["optimal_utility"] - focal["utility"],
        "allocated_items": focal["allocated_items"], "realized_value": focal["valuation"],
        "action": action, "bids": settled["package_bids"].get(FOCAL, []),
        "allocations": results["allocations"], "revenue": results["revenue"],
        "trace": [{"actor": FOCAL, "round": 1, "action": action}],
    }
