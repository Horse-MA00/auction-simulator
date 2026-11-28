# API and message protocol

## Authentication

All paths below are relative to `/api`. Except for health, registration and login, endpoints require a valid `auction_session` cookie. The cookie is HttpOnly, SameSite=Strict, and valid for 12 hours. Its Secure attribute is enabled with `AUCTION_COOKIE_SECURE=true` for HTTPS deployments.

| Method | Path | Access and result |
| --- | --- | --- |
| POST | `/auth/register` | JSON username/password; creates a `user` and signs it in |
| POST | `/auth/login` | JSON username/password and optional `portal`; sets a new session cookie |
| GET | `/auth/me` | Current `user` and `csrf_token` |
| POST | `/auth/logout` | Session + CSRF token; revokes session and clears cookie |
| GET | `/admin/users` | Administrator only; account IDs, usernames and roles |

Registration and login return `{"user":{"id":"…","username":"…","role":"user"},"csrf_token":"…"}`. The role is `user`, `auctioneer` or `admin`. Registration always creates a `user`. On login, `portal` can request one of these roles. When credentials are valid but the role differs, login returns 403 without issuing a new session. Usernames contain 3–32 ASCII letters, digits, underscores or hyphens and are normalized to lowercase. New passwords must have 5–20 characters; their leading and trailing spaces are significant. Login still accepts existing passwords created under the previous policy.

After login, send `X-CSRF-Token` with every authenticated POST. Use `/auth/me` to retrieve the token again after a page reload. The frontend sends same-origin cookies and keeps the CSRF token in memory. Login/registration must have `Content-Type: application/json`. Supplied Origin headers must exactly match the allowlist: configured `AUCTION_ALLOWED_ORIGINS` plus the platform-provided `RENDER_EXTERNAL_URL`, if present. WebSocket upgrades use the same allowlist. Request Host/forwarded headers do not grant trust, and there is no cross-origin CORS grant.

Example authenticated sequence, using the cookie jar provided by an HTTP client:

```text
POST /api/auth/login     JSON {username, password}
GET  /api/admin/users    Cookie: auction_session=…
POST /api/runs           Cookie + X-CSRF-Token + JSON configuration
POST /api/runs/ID/execute  Cookie + X-CSRF-Token
POST /api/auth/logout   Cookie + X-CSRF-Token
```

Create or promote administrators and auctioneers with the local `backend.auction_sim.admin` CLI.

## Run API

| Method | Path | Access and purpose |
| --- | --- | --- |
| GET | `/health` | Public service health |
| GET | `/runs` | Administrator: experiments; auctioneer: own hosted runs; user: assigned runs |
| POST | `/runs` | Administrator + CSRF: create a scripted experiment |
| POST | `/host/runs` | Auctioneer + CSRF: create a hosted auction for registered bidders |
| GET | `/runs/{id}` | Authorized account view |
| POST | `/runs/{id}/advance` | Administrator: apply one scripted action in an experiment. Auctioneer: apply the next auctioneer action in an own hosted run. Requires CSRF. |
| POST | `/runs/{id}/actions` | Assigned bidder + CSRF: submit a manual action in a hosted auction |
| POST | `/runs/{id}/execute` | Administrator + CSRF: run an experiment to settlement |
| GET | `/runs/{id}/events?after=0` | Authorized projected events after a cursor |
| GET | `/runs/{id}/replay?through=N` | Authorized projected run through event `N` |
| GET | `/runs/{id}/export` | Completed run JSON, with the same account restrictions |
| WebSocket | `/runs/{id}/ws?after=0` | Authenticated event batches from a persisted cursor |

The OpenAPI schema at `/docs` is the authoritative source for exact request constraints and response fields.

An administrator creates a run with integer credits. `owner_user_id` is optional; when present, it must identify an existing account returned by `/admin/users`. Leaving it absent creates a bidder that only administrators can inspect:

```json
{
  "item_name": "Demo lot",
  "reserve_price": 50,
  "mechanism": "second_price_sealed_bid",
  "bidders": [
    {"id": "alice", "name": "Alice", "valuation": 100, "budget": 100, "owner_user_id": "ACCOUNT_UUID"},
    {"id": "bob", "name": "Bob", "valuation": 90, "budget": 100}
  ]
}
```

For hosted auctions, wrap the same `config` in `{"config":{…},"bidder_usernames":{"alice":"alice-login","bob":"bob-login"}}`. Every bidder ID maps to a different registered `user` account. Hosted runs return `kind: "hosted"` and use private values. Omit scripted strategies, `owner_user_id`, and common-value signals in the hosted configuration. Existing runs without `kind` are experiments.

A manual action uses `{"bidder_id":"alice","round":1,"action_id":"CLIENT_UUID","type":"bid","payload":{"amount":80}}`. The server binds that bidder to the active account, then validates the turn, round and payload through the receiver. Refresh from the returned state and use `next_actor` and `round` when selecting the next action. Reuse `action_id` when retrying the same action for the same bidder and run. A rejected action does not advance the turn. An auctioneer waits for manual actions when the next actor is a bidder.

`mechanism` defaults to `first_price_sealed_bid`. Other formats are `second_price_sealed_bid`, `all_pay_sealed_bid`, `english_auction`, `dutch_auction`, `japanese_auction` and `xor_combinatorial`. A run progresses through `created`, `collecting`, `closed` and `settled`. Results exist only after settlement. The `responded` field records which bidders have responded in the current cycle.

| Format | Additional configuration and view fields |
| --- | --- |
| Single-item sealed | Each bidder accepts a compatible `strategy`. The default is `fixed_80`. `value_max` gives the public upper bound for the uniform equilibrium and robust strategies that require a prior. |
| Open | `price_step` is a positive integer. Dutch uses `start_price` and `reserve_price`. English and Japanese start at the reserve and use `max_price`. There are at most 1,000 price increments. Open views include `current_price`, `active_bidders` and `leader_id` once open. |
| Japanese common value | Set `value_model` to `common_value_average`. Set three private `signal` values in 0–100, zero reserve, price step 1, maximum price at least 100, and budgets at least 100. Select either `signal_fixed` or `signal_update` for all bidders. The true value used in outcomes is the integer floor of the mean signal. |
| XOR | Supply `items` as 2–8 distinct `{id, name}` entries and per-bidder `bundle_values` as up to 16 `{item_ids, amount}` entries. `reserve_price` is a minimum per package. `results.allocations` lists public winning bidder and item IDs. Outcome rows add `allocated_items`. The `package_bids` mapping follows ownership. |

For a single-item sealed auction, an ordinary user's `bids` and `outcomes` contain only owned bidders. Other bidders' `valuation`, `budget` and `owner_user_id` are `null`. First- and second-price revenue is visible to the winner's owner. All-pay revenue is visible to an account only if it owns every bidder. A user's own outcome row always shows its actual payment. These restrictions apply during replay and export as well as live reads.
For open auctions, assigned accounts can see accepted public raises, prices, resolved exits and the public settlement price. Responses to a Dutch or Japanese price are private while the tick is pending. Other bidders' private inputs and outcome rows remain restricted. XOR package amounts and valuations follow bidder ownership, and revenue is authorized on the same basis as all-pay.

An auctioneer sees public information from their hosted run, including the winner or allocation and the clearing price in open auctions. Individual sealed submissions and settlement revenue that would reveal sealed amounts are filtered.

Each run requires 2–20 bidders with unique IDs. Valuations must be positive integers; budgets and the reserve price must be nonnegative integers. Individual bids, valuations, budgets and the reserve price are capped at 1,000,000,000 credits. Total seller revenue can reach 20,000,000,000 credits across 20 bidders. `auctioneer`, `receiver` and `system` are reserved IDs. Request validation returns HTTP 422. Unauthenticated requests return 401, missing administrator/CSRF authority returns 403, and an unknown or unassigned run returns 404. Duplicate usernames return 409. Login/registration rate limits return 429 with `Retry-After`.

Every successful step is committed before its API response is returned. `/advance` and `/execute` return the existing result when the run is already settled. They do not reset the experiment. Create another run to repeat a scenario.

## Internal agent messages

The orchestrator binds the sender identity independently of the message. The receiver then validates the envelope and action. This internal interface is where a future programmed or LLM adapter can connect.

| Field | Meaning |
| --- | --- |
| `message_id` | Unique action identifier used for idempotency |
| `session_id` | Run identifier |
| `sender` | Auctioneer or bidder identifier |
| `recipient` | Intended receiver |
| `round` | Current action cycle. Sealed and XOR auctions use round 1. An English raise or a clock price change begins a new round. |
| `type` | Typed auctioneer control or bidder action |
| `payload` | Structured action-specific data |

An envelope does not grant authority by claiming an auctioneer or bidder identity. A mismatch with the bound actor is rejected. The receiver also checks phase, expected bidder, amount, budget and duplicate response rules. A rejected message leaves the auction state unchanged and produces an audit event.

An open mechanism permits `bid` and `pass` for English, `accept` and `wait` for Dutch, or `stay` and `drop_out` for Japanese. The auctioneer uses `tick` to resolve a clock price after all active bidders respond. An XOR bidder sends `package_bids` with payload `{"bids": [{"item_ids": ["a", "b"], "amount": 100}]}` or abstains.

Bidder observations contain only the actor's private inputs and allowed public state. A clock observer can see resolved ticks and public exits, while another bidder's responses at the current price remain private. Strategies and ties are deterministic for a fixed configuration. Event and run identifiers and timestamps are generated per run.

## Events, live updates and replay

Events have a run-local increasing `seq`, `type`, `actor`, `round`, `visibility`, `payload` and `created_at`. Visibility labels describe the stored event; actual account access is enforced by payload projection. Clients deduplicate by `seq` and request events after the last cursor when reconnecting. A WebSocket sends batches like:

```json
{"type": "events", "events": []}
```

When there is no new event, the server may send `{"type":"heartbeat"}`. The stream is derived from persisted events; it does not execute auction logic. REST reads remain available if a WebSocket disconnects.

Administrators receive full event payloads for experiments. Bidders receive their own bid/abstention payloads and filtered public events. Hosted auctioneers receive the public projection. Other private messages and raw rejection payloads are redacted even after settlement. The first stored event has sequence 1; replay accepts a `through` value from 1 to the run's latest event count, or omits it to replay all events.

Replay reads the persisted event sequence through the selected event and applies the same account projection rules as the live view. It does not advance a run or call an agent. The final replay matches the live settled view for that account. Export is available only after settlement and includes no broader permissions than normal reads. WebSocket authentication is rechecked while streaming; expired or revoked sessions are disconnected.
