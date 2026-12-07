# API and message protocol

## Authentication

All paths below are relative to `/api`. Except for health and login, endpoints require a valid `auction_session` cookie. The cookie is HttpOnly, SameSite=Strict, and valid for 12 hours. Its Secure attribute is enabled with `AUCTION_COOKIE_SECURE=true` for HTTPS deployments.

| Method | Path | Access and result |
| --- | --- | --- |
| POST | `/auth/login` | Lab username and password in JSON. Sets a new session cookie |
| GET | `/auth/me` | Current `user` and `csrf_token` |
| POST | `/auth/logout` | Session + CSRF token; revokes session and clears cookie |

Login returns `{"user":{"id":"…","username":"…","role":"admin"},"csrf_token":"…"}`. Lab account names contain 3–32 ASCII letters, digits, underscores or hyphens and are normalized to lowercase. New passwords must have 5–20 characters. Login accepts previously provisioned administrator passwords.

After login, send `X-CSRF-Token` with every authenticated POST. Use `/auth/me` to retrieve the token again after a page reload. The frontend sends same-origin cookies and keeps the CSRF token in memory. Login must have `Content-Type: application/json`. Supplied Origin headers must exactly match the allowlist: configured `AUCTION_ALLOWED_ORIGINS` plus the platform-provided `RENDER_EXTERNAL_URL`, if present. WebSocket upgrades use the same allowlist. Request Host/forwarded headers do not grant trust, and there is no cross-origin CORS grant.

Example authenticated sequence, using the cookie jar provided by an HTTP client:

```text
POST /api/auth/login     JSON {username, password}
GET  /api/auth/me        Cookie: auction_session=…
POST /api/runs           Cookie + X-CSRF-Token + JSON configuration
POST /api/runs/ID/execute  Cookie + X-CSRF-Token
POST /api/auth/logout   Cookie + X-CSRF-Token
```

Create a lab account with `python -m backend.auction_sim.admin create USERNAME`.

## Run API

| Method | Path | Access and purpose |
| --- | --- | --- |
| GET | `/health` | Public service health |
| GET | `/runs` | List accessible lab experiments |
| POST | `/runs` | Administrator + CSRF: create a strategy experiment |
| GET | `/runs/{id}` | Authorized account view |
| POST | `/runs/{id}/advance` | Apply the next scheduled agent action. Requires CSRF. |
| POST | `/runs/{id}/execute` | Administrator + CSRF: run an experiment to settlement |
| GET | `/runs/{id}/events?after=0` | Authorized projected events after a cursor |
| GET | `/runs/{id}/replay?through=N` | Authorized projected run through event `N` |
| GET | `/runs/{id}/export` | Completed run JSON, with the same account restrictions |
| WebSocket | `/runs/{id}/ws?after=0` | Authenticated event batches from a persisted cursor |

The OpenAPI schema at `/docs` is the authoritative source for exact request constraints and response fields.

The lab accepts integer credits. Each bidder defines its own valuation, budget and strategy.

```json
{
  "item_name": "Demo lot",
  "reserve_price": 50,
  "mechanism": "second_price_sealed_bid",
  "bidders": [
    {"id": "alice", "name": "Alice", "valuation": 100, "budget": 100},
    {"id": "bob", "name": "Bob", "valuation": 90, "budget": 100}
  ]
}
```

The lab schedules each bidder and the scripted auctioneer. Use `next_actor` and `round` to inspect progress.

`mechanism` defaults to `first_price_sealed_bid`. Other formats are `second_price_sealed_bid`, `all_pay_sealed_bid`, `english_auction`, `dutch_auction`, `japanese_auction` and `xor_combinatorial`. A run progresses through `created`, `collecting`, `closed` and `settled`. Results exist only after settlement. The `responded` field records which bidders have responded in the current cycle.

| Format | Additional configuration and view fields |
| --- | --- |
| Single-item sealed | Each bidder accepts a compatible `strategy`. The default is `fixed_80`. `value_max` gives the public upper bound for the uniform equilibrium and robust strategies that require a prior. |
| Open | `price_step` is a positive integer. Dutch uses `start_price` and `reserve_price`. English and Japanese start at the reserve and use `max_price`. There are at most 1,000 price increments. Open views include `current_price`, `active_bidders` and `leader_id` once open. |
| Japanese common value | Set `value_model` to `common_value_average`. Set three private `signal` values in 0–100, zero reserve, price step 1, maximum price at least 100, and budgets at least 100. Select either `signal_fixed` or `signal_update` for all bidders. The true value used in outcomes is the integer floor of the mean signal. |
| XOR | Supply `items` as 2–8 distinct `{id, name}` entries and per-bidder `bundle_values` as up to 16 `{item_ids, amount}` entries. `reserve_price` is a minimum per package. `results.allocations` lists public winning bidder and item IDs. Outcome rows add `allocated_items`. The `package_bids` mapping groups submissions by bidder ID. |

The lab account can inspect the full experiment, including live bids and all outcomes. The agent observation is built separately so that an agent receives only its own private fields and the mechanism's public information.

Each run requires 2–20 bidders with unique IDs. Valuations must be positive integers; budgets and the reserve price must be nonnegative integers. Individual bids, valuations, budgets and the reserve price are capped at 1,000,000,000 credits. Total seller revenue can reach 20,000,000,000 credits across 20 bidders. `auctioneer`, `receiver` and `system` are reserved IDs. Request validation returns HTTP 422. Unauthenticated requests return 401, missing administrator/CSRF authority returns 403, and an unknown or inaccessible experiment returns 404. Login rate limits return 429 with `Retry-After`.

Every successful step is committed before its API response is returned. `/advance` and `/execute` return the existing result when the run is already settled. They do not reset the experiment. Create another run to repeat a scenario.

## Strategy library and experiments

The lab endpoints require an administrator session. All POST requests use the session CSRF token. `GET /lab/catalog` returns the built-in strategy choices by mechanism, `default_models` by provider, and the original OpenAI `default_model`. `POST /lab/strategies` accepts JSON with `name`, `kind` (`python` or `markdown`) and the exact UTF-8 file contents in `source`. It returns immutable version metadata including `id`, `sha256` and `version`. `GET /lab/strategies` lists only the active account's assets.

Pass `agent_id` in place of `strategy` on an experiment bidder. For Markdown seats, set `llm_provider` (`openai` or `openrouter`), `llm_model` and `max_llm_calls` at creation. An omitted provider selects OpenAI. Omit the model to use the selected provider’s catalog default. The default call limit is 25. External seats support private-value experiments. The common-value benchmark uses its paired built-in policies.

For an external experiment, POST to the existing advance/execute endpoint with an optional JSON body. `expected_event_count` guards against stale commands. Pass a key for the run’s provider in `api_key` when the command will execute a Markdown bidder. A busy or stale turn returns HTTP 409; an invalid decision or provider error returns HTTP 422. A failure leaves committed earlier turns intact. A settled run can be replayed or exported without a key. Its administrator export adds `agent_attempts` with status, model, revision, token counts and elapsed time.

The experiment owner can read `GET /runs/{run_id}/agent-attempts` during a run or after settlement. It returns the latest 20 attempts, the total count, and the run's model call budget, usage and remaining calls. Each attempt records its status and any available timing and token counts.

`POST /lab/comparison/trials` runs one arm of a matched sealed-bid experiment. Supply a UUID in `request_id` and reuse that ID to retry the same trial. Use the same seed, scenario index and mechanism for each arm. For a Markdown strategy, the sealed comparison group and its trial take `provider` and `model`. Supply `api_key` with the trial request. The response includes the persisted run ID, completion status, focal utility, revenue and allocative efficiency. The comparison interface combines completed pairs and can export the per-trial rows.

## Sequential auctions

Each run belongs to the administrator who created it. The focal bidder carries its remaining budget across ten second-price auctions. The response includes the current round, balance, cumulative utility, completed rounds and forecast.

| Method | Path | Request and result |
| --- | --- | --- |
| POST | `/lab/sequential/runs` | Send a `request_id` UUID, `policy` (`fixed_80`, `pacing`, `dp` or `deepseek`), `chance` (40, 50, 60, 70 or 80 percent), integer `seed` and boolean `checkpoint`. A checkpoint starts at round nine after eight fixed-policy rounds. Reusing a request ID with the same settings returns the saved run. |
| GET | `/lab/sequential/runs/{id}` | Read the saved run and its round history. |
| POST | `/lab/sequential/runs/{id}/advance` | Send `expected_round` and, for a DeepSeek turn, `api_key`. A successful call settles one round. A busy, completed or stale round returns HTTP 409. |

## Internal agent messages

The orchestrator binds the sender identity independently of the message. The receiver then validates the envelope and action. Built-in agents, sandboxed Python strategies and Markdown model adapters submit actions through this interface.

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

Bidder observations contain only the actor's private inputs and allowed public state. A clock observer can see resolved ticks and public exits, while another bidder's responses at the current price remain private. Built-in strategies and tie-breaking are deterministic for a fixed configuration. Model decisions can vary on a fresh run. Replay uses the recorded actions. Event and run identifiers and timestamps are generated per run.

## Events, live updates and replay

Events have a run-local increasing `seq`, `type`, `actor`, `round`, `visibility`, `payload` and `created_at`. The visibility label records whether the mechanism treats the event as public or private. Reading an event requires access to its experiment. Clients deduplicate by `seq` and request events after the last cursor when reconnecting. A WebSocket sends batches like:

```json
{"type": "events", "events": []}
```

When there is no new event, the server may send `{"type":"heartbeat"}`. The stream is derived from persisted events; it does not execute auction logic. REST reads remain available if a WebSocket disconnects.

The lab account receives the experiment’s full event history. The first stored event has sequence 1; replay accepts a `through` value from 1 to the run's latest event count, or omits it to replay all events.

Replay reads the persisted event sequence through the selected event and applies the same account projection rules as the live view. It does not advance a run or call an agent. The final replay matches the live settled view for that account. Export is available only after settlement and includes no broader permissions than normal reads. WebSocket authentication is rechecked while streaming; expired or revoked sessions are disconnected.

## Recorded decision explanations

Accepted bidder events can include `decision_note` alongside their action payload in Event history and in the JSON export. Its `source` is `model`, `python`, or `rule`. A model gives one short explanation alongside its action. The text is a self-report that can be checked against the observation, submitted bid and settlement. Only the final answer is used for the note. Uploaded Python strategies may return an optional string `summary` next to `type` and `payload`. Notes are limited to 240 characters. Built-in strategies record their applied rule. Notes are excluded from bidder observations and public event projections. Earlier events without notes remain readable.
