# Architecture

The implementation is a modular Python service and a React client. It supports three single-item sealed-bid formats, English, Dutch and Japanese single-item auctions, and sealed XOR package auctions. Administrators run scripted experiments. Auctioneers host auctions in which assigned participants submit manual actions.

```text
React experiment / auctioneer / bidder workspaces
    │ Session cookie + REST commands and reads / WebSocket events
    ▼
FastAPI authentication and account authorization
    │ advance one scheduled actor, run an experiment, or submit a manual action
    ▼
Receiver and synchronizer ← Scripted auctioneer / scripted and human bidders
    │ validate sender, session, round, order and action
    ▼
Deterministic mechanism rules and settlement
    │ snapshot + ordered events in one transaction
    ▼
SQLAlchemy store (SQLite or PostgreSQL)
    │ replay reducer + account-specific projection
    ▼
Authorized run, event, replay and export views
```

## Responsibilities

The **API** authenticates account sessions and exposes run creation, progression, observation, replay and export. Administrators configure and execute scripted experiments. Auctioneers operate their own hosted runs and use registered usernames to assign bidder seats. An assigned bidder can submit a typed action in a hosted run on its turn. The API binds the action to the authenticated bidder before sending it to the receiver. Both modes use the same mechanism rules and storage.

The **authentication service** stores Argon2id password hashes and opaque sessions. The browser receives a 12-hour HttpOnly, SameSite=Strict cookie; the database stores only its token hash. Registration always creates a bidder account. Administrator and auctioneer creation or promotion require the local operator CLI. An additive role grant preserves the existing account schema. Logout and role promotion revoke sessions. Database-backed rate limits bound login and registration attempts across processes.

The **access projection** applies the same ownership policy to ordinary reads, lists, events, replay, export and WebSockets. It removes other bidders' private fields before serialization. The administrator view includes all bidder data, including live sealed bids, for experiment inspection. That operator privilege is never added to a scripted bidder's observation.

The **scripted auctioneer** follows the scheduled mechanism control action. In hosted mode the auctioneer account triggers each control action so the receiver can wait for the assigned bidders. The **scripted bidder** selects a strategy from its configuration and receives only its own private inputs and the mechanism's public observation. Each scripted bidder can use a different strategy in a private-value experiment. In the three-bidder Japanese common-value benchmark, the cohort shares a policy so that participants can interpret each other's observed exits.

The **receiver** is the only path for agent actions. It checks a message against the actor bound by the orchestrator, the run and the current phase. It rejects unknown senders, stale rounds, duplicate/conflicting messages and illegal actions. Invalid messages are recorded without advancing the auction state. Retries of the same message are idempotent.

The **rule engine** (`engine.py`) dispatches on the run's `mechanism` to a mechanism object in `mechanisms.py`. A mechanism owns the next scheduled actor, action validation, event application, settlement and which settlement amounts an ordinary account may see. The three sealed-bid mechanisms share scheduling and allocation: the highest bid at or above the reserve wins and ties follow the configured bidder order. They differ only in payments:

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

An administrator can inspect and advance all scripted experiments. Experiment inspection includes live bids. An auctioneer can advance only their own hosted run and sees its public projection. In open auctions that includes the public clearing price.

A bidder account can inspect only runs containing an assigned seat. Its own bidders' inputs, submissions and outcome rows are visible. An open auction shares its resolved public prices and actions with all assigned viewers. For sealed auctions, other bidders' inputs and submissions stay private. First- and second-price revenue is hidden unless the account owns the winner. All-pay and XOR revenue is hidden unless the account owns every bidder. The XOR allocation identifies winning bidders and their items, while winning amounts stay in authorized outcome rows.

Each scripted bidder receives only its own private fields and permitted public information from the agent observation interface.

Event payloads are projected by an explicit allowlist. Rejected raw messages are redacted for ordinary users even if the actor is theirs, because their payloads may contain arbitrary data. Replay reconstructs an event prefix before projection so a later settlement does not leak into an earlier state. Exports require a settled run and retain the caller's access restrictions. WebSocket authentication is checked again during streaming so logout or expiry closes the connection.

Authenticated HTTP mutations require a session-specific `X-CSRF-Token`; registration and login require JSON and validate any supplied Origin. The configured Origin allowlist also applies to WebSockets. On Render, the service's platform-provided `RENDER_EXTERNAL_URL` is included at startup; custom domains require explicit configuration. Trust is never derived from request Host or forwarded headers. Frontend and API use a shared origin or the Vite development proxy, without permissive CORS. The default local deployment binds to loopback. HTTPS deployments should set `AUCTION_COOKIE_SECURE=true`.

## Boundaries for later work

New strategies should implement the same observation-to-action interface. A future LLM adapter can construct a prompt from an observation and return a validated action. Such an adapter will need timeout, retry and cost controls before it is enabled. No model output should mutate state directly.

The built-in v0 agents finish immediately, so the runner calls them inside the database transaction. A future network-based agent must make its request outside that transaction, then revalidate the expected phase and actor when its response returns. Holding the run/database lock during an LLM request would block progress; this runner must be extended before adding remote providers.

Integer credits make settlement exact. Analytical bidding strategies and the common-value clock are discretized benchmarks, with outcome differences at ties and price steps. New formats should define their legal transitions and public events alongside settlement tests.
