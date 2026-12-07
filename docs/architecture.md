# Architecture

The implementation is a modular Python service and a React client. It supports three single-item sealed-bid formats, English, Dutch and Japanese single-item auctions, and sealed XOR package auctions. Experiment Lab runs programmed and LLM bidder strategies under a scripted auctioneer.

```text
React Experiment Lab
    │ Session cookie + REST commands and reads / WebSocket events
    ▼
FastAPI authentication and account authorization
    │ advance one scheduled actor or run an experiment to settlement
    ▼
Receiver and synchronizer ← Scripted auctioneer / built-in, Python or LLM bidders
    │ validate sender, session, round, order and action
    ▼
Deterministic mechanism rules and settlement
    │ snapshot + ordered events in one transaction
    ▼
SQLAlchemy store (SQLite or PostgreSQL)
    │ replay reducer and experiment access checks
    ▼
Authorized run, event, replay and export views
```

## Responsibilities

The **API** authenticates lab accounts and exposes experiment creation, execution, inspection, replay and export. The receiver binds each strategy action to its scheduled seat.

The **authentication service** stores Argon2id password hashes and opaque sessions. The administrator CLI provisions lab accounts. Login issues a 12-hour HttpOnly, SameSite=Strict cookie. The database stores its token hash and enforces the login rate limit across processes. Logout revokes the session.

The **scripted auctioneer** follows the scheduled mechanism control action. The **scripted bidder** selects a strategy from its configuration and receives only its own private inputs and the mechanism's public observation. Each scripted bidder can use a different strategy in a private-value experiment. In the three-bidder Japanese common-value benchmark, the cohort shares a policy so that participants can interpret each other's observed exits.

The **receiver** is the only path for agent actions. It checks a message against the actor bound by the orchestrator, the run and the current phase. It rejects unknown senders, stale rounds, duplicate/conflicting messages and illegal actions. Invalid messages are recorded without advancing the auction state. Retries of the same message are idempotent.

The **rule engine** (`engine.py`) dispatches on the run's `mechanism` to a mechanism object in `mechanisms.py`. A mechanism owns the next scheduled actor, action validation, event application, settlement and the information each bidder can observe. The three sealed-bid mechanisms share scheduling and allocation: the highest bid at or above the reserve wins and ties follow the configured bidder order. They differ only in payments:

| Mechanism | Winner pays | Other bidders pay |
| --- | --- | --- |
| `first_price_sealed_bid` | Its own bid | 0 |
| `second_price_sealed_bid` | The larger of the reserve and the highest other submitted bid | 0 |
| `all_pay_sealed_bid` | Its own bid | Their own submitted bids, including bids below the reserve and when there is no sale; abstentions pay 0 |

Revenue is the sum of payments. Utility is the realized value of the allocation less payment, with a value of zero for no allocation. `dynamic.py` extends scheduling with price steps and public state, and `combinatorial.py` solves sealed XOR allocations exactly using an occupied-items bitmask. Each mechanism defines legal actions, transitions, settlement, and public event payloads through the mechanism interface. The receiver persists committed transitions, and replay applies the same mechanism without calling agents.

The **store** uses SQLAlchemy with SQLite or PostgreSQL and saves the authoritative snapshot and event history atomically. SQLite uses `BEGIN IMMEDIATE`; PostgreSQL locks the run row during mutations so requests cannot settle one run twice. PostgreSQL read transactions use a consistent snapshot for state and event projection. No WebSocket connection owns the run: disconnecting the UI does not discard committed progress.

The **replay reducer** reconstructs a run at an event sequence number without rerunning agents. It must reproduce the final allocation and payment and keep future bids/results absent when replaying an earlier phase. Run metadata and the event order support inspection after a restart.

## State machine

| Current state | Accepted next action | Result |
| --- | --- | --- |
| `created` | Auctioneer opens | `collecting` |
| `collecting` | Next bidder submits or abstains | Remains `collecting`; response recorded |
| `collecting`, all bidders responded | Auctioneer closes | `closed` |
| `closed` | Auctioneer settles | `settled` |
| `settled` | No further auction actions | Existing result returned by progression API |

The table describes the sealed-bid lifecycle. Sealed and XOR submissions are collected without showing the previous bidder's action to the next one. English raises are published immediately, and a new raise starts another response cycle. Dutch and Japanese prices remain frozen while scheduled bidders respond. The auctioneer resolves those responses as a group and publishes a single tick outcome before the next price. Persisted events carry the round in which the action occurred.

## Information access

Lab administrators can inspect built-in experiments and their own experiments with uploaded strategies. The experiment view includes live bids, valuations and private strategy inputs. Each agent receives only its own private information and public observations permitted by its auction mechanism.

Lists, details, replay, event streams and exports enforce the same experiment access policy. Replay reconstructs only the chosen event prefix. Exports require settlement. WebSocket sessions are rechecked during streaming so logout and expiry close the connection.

Authenticated HTTP mutations require a session-specific `X-CSRF-Token`; login requires JSON and validates any supplied Origin. The configured Origin allowlist also applies to WebSockets. On Render, the service's platform-provided `RENDER_EXTERNAL_URL` is included at startup; custom domains require explicit configuration. Trust is never derived from request Host or forwarded headers. Frontend and API use a shared origin or the Vite development proxy, without permissive CORS. The default local deployment binds to loopback. HTTPS deployments should set `AUCTION_COOKIE_SECURE=true`.

## External bidder decisions

An uploaded Python class or a Markdown-driven model bidder receives the filtered observation and returns a decision with `type` and `payload`. The receiver supplies the sender, run, round, and message ID. It uses the same mechanism validator and settlement rules as the built-in bidder. Uploaded assets belong to their author. A run records the version ID and SHA-256 digest for each external seat.

Under the run write lock, the receiver records a running attempt for the current actor and state revision. It releases the lock before running a sandbox or making an HTTPS request. On return it reacquires the lock, checks the actor, revision and claim and commits the decision with the attempt status. Concurrent callers receive a conflict. An interrupted worker's lease expires after 120 seconds. A dispatched model attempt consumes one call from the run's limit, including a timeout with an unknown upstream result.

Each Python decision runs in a fresh resource-limited Monty worker with only the projected observation as input. At creation, each Markdown run records its provider and model. The backend sends the Markdown and observation to that provider’s fixed Responses endpoint and uses the key supplied for that request. A run created before provider selection uses OpenAI. A successful response must match a mechanism-specific action schema and pass the receiver's validation. Completed-run admin exports include attempt counts, outcomes, timings and available token counts. Replay reduces the stored event sequence.

Integer credits make settlement exact. Analytical bidding strategies and the common-value clock are discretized benchmarks, with outcome differences at ties and price steps. New formats should define their legal transitions and public events alongside settlement tests.
