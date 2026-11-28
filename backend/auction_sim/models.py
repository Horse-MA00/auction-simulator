"""Strict message/configuration schemas. All monetary quantities are integer credits."""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_CREDITS = 1_000_000_000
MAX_BIDDERS = 20
Credits = Annotated[int, Field(strict=True, ge=0, le=MAX_CREDITS)]
AuctionRevenue = Annotated[int, Field(strict=True, ge=0, le=MAX_BIDDERS * MAX_CREDITS)]
MechanismName = Literal["first_price_sealed_bid", "second_price_sealed_bid", "all_pay_sealed_bid"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class BidderConfig(StrictModel):
    id: str = Field(min_length=1, max_length=32, pattern=r"^[a-zA-Z0-9_-]+$")
    name: str = Field(min_length=1, max_length=60)
    valuation: Annotated[int, Field(strict=True, ge=1, le=MAX_CREDITS)]
    budget: Credits
    owner_user_id: str | None = Field(default=None, min_length=1, max_length=64)


class RunConfig(StrictModel):
    item_name: str = Field(min_length=1, max_length=120)
    reserve_price: Credits = 0
    mechanism: MechanismName = "first_price_sealed_bid"
    bidders: list[BidderConfig] = Field(min_length=2, max_length=MAX_BIDDERS)

    @model_validator(mode="after")
    def unique_bidders(self):
        ids = [bidder.id for bidder in self.bidders]
        if len(ids) != len(set(ids)):
            raise ValueError("Bidder IDs must be unique")
        if set(ids) & {"auctioneer", "receiver", "system"}:
            raise ValueError("Bidder ID is reserved by the simulator")
        return self


class Message(StrictModel):
    message_id: str = Field(min_length=1, max_length=128)
    session_id: str = Field(min_length=1, max_length=64)
    sender: str = Field(min_length=1, max_length=32)
    recipient: Literal["receiver"] = "receiver"
    round: Annotated[int, Field(strict=True, ge=1)] = 1
    type: Literal["open", "bid", "abstain", "close", "settle"]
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


class Settlement(StrictModel):
    winner_id: str | None
    winning_bid: Credits | None
    revenue: AuctionRevenue
    outcomes: list[Outcome]


class BidderView(StrictModel):
    id: str
    name: str
    valuation: Credits | None
    budget: Credits | None
    owner_user_id: str | None = None


class SettlementView(StrictModel):
    winner_id: str | None
    winning_bid: Credits | None
    revenue: AuctionRevenue | None
    outcomes: list[Outcome]


class RunView(StrictModel):
    item_name: str
    reserve_price: Credits
    mechanism: MechanismName
    bidders: list[BidderView]
    id: str
    status: Literal["created", "collecting", "closed", "settled"]
    round: int
    responded: list[str]
    bids: dict[str, int] | None
    results: SettlementView | None
    created_at: str
    updated_at: str
    event_count: int
    next_actor: str | None


class RunsResponse(StrictModel):
    runs: list[RunView]


class Event(StrictModel):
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


class RegistrationCredentials(Credentials):
    password: str = Field(min_length=5, max_length=20)


class UserView(StrictModel):
    id: str
    username: str
    role: Literal["admin", "user"]


class AuthResponse(StrictModel):
    user: UserView
    csrf_token: str


class UsersResponse(StrictModel):
    users: list[UserView]
