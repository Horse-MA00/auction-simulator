"""Strict message/configuration schemas. All monetary quantities are integer credits."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, SecretStr, model_validator

MAX_CREDITS = 1_000_000_000
MAX_BIDDERS = 20
MAX_ITEMS = 8
MAX_BUNDLES = 16
MAX_PRICE_STEPS = 1000
Credits = Annotated[int, Field(strict=True, ge=0, le=MAX_CREDITS)]
AuctionRevenue = Annotated[int, Field(strict=True, ge=0, le=MAX_BIDDERS * MAX_CREDITS)]
Identifier = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[a-zA-Z0-9_-]+$")]
Signal = Annotated[int, Field(strict=True, ge=0, le=100)]
MechanismName = Literal[
    "first_price_sealed_bid", "second_price_sealed_bid", "all_pay_sealed_bid",
    "english_auction", "dutch_auction", "japanese_auction", "xor_combinatorial",
]
StrategyName = Literal[
    "fixed_80", "truthful", "equilibrium", "robust", "value_threshold",
    "bundle_80", "bundle_truthful", "signal_update", "signal_fixed",
]
ValueModel = Literal["private", "common_value_average"]
DYNAMIC_MECHANISMS = {"english_auction", "dutch_auction", "japanese_auction"}
STRATEGIES = {
    "first_price_sealed_bid": ("fixed_80", "truthful", "equilibrium", "robust"),
    "second_price_sealed_bid": ("fixed_80", "truthful", "equilibrium"),
    "all_pay_sealed_bid": ("fixed_80", "truthful", "equilibrium"),
    "english_auction": ("value_threshold",),
    "dutch_auction": ("value_threshold", "equilibrium"),
    "japanese_auction": ("value_threshold",),
    "xor_combinatorial": ("bundle_80", "bundle_truthful"),
}
SIGNAL_STRATEGIES = ("signal_update", "signal_fixed")
AgentKind = Literal["python", "markdown"]
ProviderName = Literal["openai", "openrouter"]
ModelName = Annotated[str, Field(
    max_length=128, pattern=r"^(?:[A-Za-z0-9][A-Za-z0-9._-]*/)?[A-Za-z0-9][A-Za-z0-9._:-]*$",
)]
AgentId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
CallLimit = Annotated[int, Field(strict=True, ge=1, le=1000)]


class StrategyUpload(BaseModel):
    # Preserve Python indentation and Markdown exactly for versioning.
    model_config = ConfigDict(extra="forbid")
    kind: AgentKind
    name: str = Field(min_length=1, max_length=64)
    source: str = Field(min_length=1, max_length=32768)


class ExecutionOptions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key: SecretStr | None = Field(default=None, max_length=1024)
    model: ModelName | None = None
    expected_event_count: Annotated[int, Field(ge=1, strict=True)] | None = None


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class AuctionItem(StrictModel):
    id: Identifier
    name: str = Field(min_length=1, max_length=60)


class BundleAmount(StrictModel):
    item_ids: list[Identifier] = Field(min_length=1, max_length=MAX_ITEMS)
    amount: Credits


class PackageBidsPayload(StrictModel):
    bids: list[BundleAmount] = Field(min_length=1, max_length=MAX_BUNDLES)


class BidderConfig(StrictModel):
    id: str = Field(min_length=1, max_length=32, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(min_length=1, max_length=60)
    valuation: Annotated[int, Field(strict=True, ge=1, le=MAX_CREDITS)]
    budget: Credits
    strategy: StrategyName | None = None
    agent_id: AgentId | None = None
    bundle_values: list[BundleAmount] | None = Field(default=None, max_length=MAX_BUNDLES)
    signal: Signal | None = None


DEFAULT_ITEM_NAME = "item"


class RunConfig(StrictModel):
    item_name: str = Field(default=DEFAULT_ITEM_NAME, min_length=1, max_length=120)
    reserve_price: Credits = 0
    mechanism: MechanismName = "first_price_sealed_bid"
    bidders: list[BidderConfig] = Field(min_length=2, max_length=MAX_BIDDERS)
    items: list[AuctionItem] | None = Field(default=None, min_length=2, max_length=MAX_ITEMS)
    value_max: Annotated[int, Field(strict=True, ge=1, le=MAX_CREDITS)] | None = None
    start_price: Credits | None = None
    max_price: Credits | None = None
    price_step: Annotated[int, Field(strict=True, ge=1, le=MAX_CREDITS)] | None = None
    value_model: ValueModel = "private"
    llm_provider: ProviderName | None = None
    llm_model: ModelName | None = None
    max_llm_calls: CallLimit | None = None

    @model_validator(mode="after")
    def unique_bidders(self):
        ids = [bidder.id for bidder in self.bidders]
        if len(ids) != len(set(ids)):
            raise ValueError("Bidder IDs must be unique")
        if set(ids) & {"auctioneer", "receiver", "system"}:
            raise ValueError("Bidder ID is reserved by the simulator")
        if self.mechanism in DYNAMIC_MECHANISMS:
            self.validate_clock()
        elif any(
            value is not None for value in (self.start_price, self.max_price, self.price_step)
        ):
            raise ValueError("Only open auctions accept clock settings")
        self.validate_bundles()
        self.validate_strategies()
        return self

    def validate_clock(self):
        if self.price_step is None:
            self.price_step = 1
        if self.mechanism == "dutch_auction":
            if self.max_price is not None:
                raise ValueError("Dutch auctions use start_price and reserve_price")
            if self.start_price is None:
                self.start_price = max(100, self.reserve_price)
            distance = self.start_price - self.reserve_price
        else:
            if self.start_price is not None and self.start_price != self.reserve_price:
                raise ValueError("Ascending auctions start at the reserve price")
            self.start_price = self.reserve_price
            if self.max_price is None:
                self.max_price = min(MAX_CREDITS, self.reserve_price + 100 * self.price_step)
            distance = self.max_price - self.reserve_price
        if not 0 <= distance <= MAX_PRICE_STEPS * self.price_step:
            raise ValueError("Price bounds must cover at most 1000 increments from the reserve")

    def validate_bundles(self):
        if self.mechanism != "xor_combinatorial":
            if self.items is not None or any(b.bundle_values is not None for b in self.bidders):
                raise ValueError("Packages are only supported in XOR auctions")
            return
        item_ids = {item.id for item in self.items or []}
        if self.items is None or len(item_ids) != len(self.items):
            raise ValueError("XOR auctions require 2–8 items with unique IDs")
        for bidder in self.bidders:
            seen: set[frozenset[str]] = set()
            for entry in bidder.bundle_values or []:
                bundle = frozenset(entry.item_ids)
                if len(bundle) != len(entry.item_ids) or not bundle <= item_ids or bundle in seen:
                    raise ValueError("Each bundle valuation needs a unique set of known item IDs")
                seen.add(bundle)

    def validate_strategies(self):
        common = self.value_model == "common_value_average"
        if any(b.agent_id and (b.strategy or common) for b in self.bidders):
            raise ValueError("Select one strategy per seat in a private-value experiment")
        allowed = SIGNAL_STRATEGIES if common else STRATEGIES[self.mechanism]
        if common and (
            self.mechanism != "japanese_auction"
            or len(self.bidders) != 3
            or self.reserve_price != 0
            or self.price_step != 1
            or self.max_price is None
            or self.max_price < 100
            or any(b.signal is None or b.budget < 100 for b in self.bidders)
        ):
            raise ValueError(
                "The common-value clock needs three Japanese-auction bidders with signals, "
                "budgets of at least 100, reserve 0, step 1 and a maximum price of at least 100"
            )
        selected = {b.strategy or allowed[0] for b in self.bidders}
        if not selected <= set(allowed):
            raise ValueError("Selected strategy is unavailable for this auction")
        if common and len(selected) != 1:
            raise ValueError("Select the same signal strategy for all three bidders")
        if not common and any(b.signal is not None for b in self.bidders):
            raise ValueError("Private signals require the common-value clock")
        prior_equilibrium = (
            "equilibrium" in selected and self.mechanism != "second_price_sealed_bid"
        )
        if prior_equilibrium or "robust" in selected:
            if self.value_max is None or any(b.valuation > self.value_max for b in self.bidders):
                raise ValueError("Set a valuation bound at least as large as all valuations")
        if prior_equilibrium and (
            self.reserve_price != 0 or any(b.budget < b.valuation for b in self.bidders)
        ):
            raise ValueError("The uniform equilibrium assumes zero reserve and sufficient budgets")


class Message(StrictModel):
    # In-process strategy metadata, excluded from the wire envelope and its idempotency key.
    _rule_summary: str | None = PrivateAttr(default=None)
    message_id: str = Field(min_length=1, max_length=128)
    session_id: str = Field(min_length=1, max_length=64)
    sender: str = Field(min_length=1, max_length=32)
    recipient: Literal["receiver"] = "receiver"
    round: Annotated[int, Field(strict=True, ge=1)] = 1
    type: Literal[
        "open", "bid", "abstain", "close", "settle", "pass", "accept", "wait",
        "stay", "drop_out", "tick", "package_bids",
    ]
    payload: dict = Field(default_factory=dict)


class BidPayload(StrictModel):
    amount: Credits


class AbstainPayload(StrictModel):
    reason: str = Field(min_length=1, max_length=160)


class EmptyPayload(StrictModel):
    pass


class Outcome(StrictModel):
    bidder_id: str
    valuation: Credits
    bid: Credits | None
    payment: Credits
    utility: int
    won: bool
    allocated_items: list[Identifier] | None = None


class Allocation(StrictModel):
    bidder_id: Identifier
    item_ids: list[Identifier]


class Settlement(StrictModel):
    winner_id: str | None
    winning_bid: Credits | None
    revenue: AuctionRevenue
    outcomes: list[Outcome]
    allocations: list[Allocation] | None = None


class BidderView(StrictModel):
    id: str
    name: str
    valuation: Credits
    budget: Credits
    strategy: StrategyName | None = None
    agent_id: AgentId | None = None
    agent_kind: AgentKind | None = None
    agent_name: str | None = None
    agent_version: int | None = None
    agent_sha256: str | None = None
    bundle_values: list[BundleAmount] | None = None
    signal: Signal | None = None


class TrialMetadata(StrictModel):
    seed: int
    scenario_index: int
    request_digest: str


class RunView(StrictModel):
    experiment_name: str
    item_name: str
    reserve_price: Credits
    mechanism: MechanismName
    bidders: list[BidderView]
    id: str
    status: Literal["created", "collecting", "closed", "settled"]
    round: int
    responded: list[str]
    bids: dict[str, int] | None
    results: Settlement | None
    created_at: str
    updated_at: str
    event_count: int
    next_actor: str | None
    current_price: Credits | None = None
    active_bidders: list[Identifier] | None = None
    leader_id: Identifier | None = None
    items: list[AuctionItem] | None = None
    package_bids: dict[str, list[BundleAmount]] | None = None
    start_price: Credits | None = None
    max_price: Credits | None = None
    price_step: Credits | None = None
    value_max: Credits | None = None
    value_model: ValueModel = "private"
    llm_provider: ProviderName | None = None
    llm_model: ModelName | None = None
    max_llm_calls: CallLimit | None = None
    trial: TrialMetadata | None = None


class RunsResponse(StrictModel):
    runs: list[RunView]


class DecisionNote(StrictModel):
    source: Literal["model", "python", "rule"]
    text: str = Field(min_length=1, max_length=240)


class Event(StrictModel):
    decision_note: DecisionNote | None = None
    seq: int
    type: str
    actor: str
    round: int
    visibility: Literal["public", "private"]
    payload: dict
    message_id: str | None
    created_at: str


class EventsResponse(StrictModel):
    events: list[Event]


class Credentials(BaseModel):
    # Passwords must not inherit StrictModel's whitespace stripping.
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=3, max_length=32, pattern=r"^[a-zA-Z0-9_-]+$")
    # Login continues to accept passwords created under the previous policy.
    password: str = Field(min_length=1, max_length=128)


class UserView(StrictModel):
    id: str
    username: str
    role: Literal["admin"]


class AuthResponse(StrictModel):
    user: UserView
    csrf_token: str
