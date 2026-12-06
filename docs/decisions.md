# Design decisions

Short records of the non-obvious choices: what was decided, why, and what would change it.

## D1. A separate service that reads Rentque's schema, not its code

The copilot is a Python service next to Rentque (Next.js + Drizzle), not a module inside it.
It reads the same Postgres tables, but only a subset, recorded in `db/rentque_schema.sql`.
That file is **generated** (`scripts/sync_schema.sh`) from a local database migrated with
Rentque's own Drizzle migrations, so tests run against the real table shapes rather than a
hand-written imitation. Re-run the script when Rentque changes one of those tables.

## D2. Tenant isolation, twice over

The model must never see another business's data, and branch staff must not see other
branches (Rentque's `outletScopeFor` / `resolveOutletScope` rules, ported as
`TenantContext.outlet_scope` / `resolve_outlet`).

1. **Who is asking is never model input.** `TenantContext` is built by the server and
   travels in LangGraph's `RunnableConfig`, not in graph state or tool arguments. Tool input
   schemas have no shop/outlet/user id and forbid extra fields. A prompt such as "show shop
   X" has nothing to fill in.
2. **The database enforces it too.** The runtime role `copilot_ro` can read only the views in
   the `copilot` schema (`db/copilot_views.sql`), never Rentque's tables. Views filter on
   `app.shop_id` / `app.outlet_id`, set per transaction with `set_config(..., true)`. When no
   scope is set they return **nothing** (fail closed). They also leave out PII and owner-only
   columns (customer phone/email, `buying_price`). So a tool bug that drops a `WHERE` still
   cannot leak across tenants. `tests/test_db_isolation.py` checks this with no tool code
   involved.

Custom settings like `app.shop_id` can be changed by any session that can run SQL. That is
acceptable because the copilot never runs model-written SQL (tools only); the views defend
against tool bugs, not against arbitrary SQL.

**Production rollout** of the `copilot` schema and role on Rentque's database is a separate
step that needs the owner's explicit approval. Week 1 runs only on local demo/test databases.

## D3. Availability is a port of Rentque's `computeCapacity`, pinned by parity tests

"Is it free?" must give the same answer as Rentque's booking screen.
`copilot/tools/capacity.py` ports `computeCapacity` and `capacityReason`
(`src/server/bookings/availability.ts`) rule for rule:
- hard-blocked statuses
- withdrawn items
- capacity minus open repair/cleaning units
- per-day peak usage
- same reason strings

`tests/test_capacity_parity.py` has one test per rule, with Rentque's message strings copied
verbatim.

Rentque only loads booking lines that overlap the requested window. Because the window is
contiguous, a day outside it can never be the peak, so the port also equals a plain in-window
calculation. A test pins this.

**Long-term:** duplicated business logic drifts. The durable fix is an internal, authenticated
Rentque endpoint (e.g. `POST /api/internal/availability`) that the copilot calls, making
Rentque the single source of truth. The parity tests then become contract tests for that
endpoint.

## D4. What "dead stock" means

A physical item (variation) is dead for N days when it was not out with a customer on any of
the last N days, today included:
- **"Out" means** a booking line in `confirmed`, `pickup_pending`, `rented`, `return_pending`,
  `returned` or `overdue`. `draft` and `cancelled` lines never left the shelf.
- **Items still with a customer** (`rented`, or `overdue` past their return date) count as out
  up to today.
- **Excluded:** items added fewer than N days ago, retired items, and inactive products.
- **Extra detail:** each item reports `last_rented_on` and `days_idle` (since the last rental,
  or since it was added), plus `has_upcoming_booking`. An item idle for 60 days but booked
  next week is still listed, but flagged.

Rentque's own "not rented" report (`getNotRentedProducts`) works per *catalogue product*. The
copilot works per *physical item* because that is what sits on a shelf and can be sold off.

## D5. Search is word-AND matching, not embeddings (for inventory)

Item names are short and structured (colour + style + category), and staff type them that
way. Each query word must match the product name, category, colour or SKU (substring), or be
exactly the size. The matcher:
- folds plurals naively ("sets" → "set")
- treats "jewellery"/"jewelry" as the same word
- lets one-letter words match only sizes, so "kaftan L" doesn't match every name containing
  an "l"

Malayalam and Arabic questions work because the prompt tells the model to translate item
words into English tool arguments. The evals check this.

Vector search arrives in week 2 for **policy documents** (free text), where it pays off.

## D6. Queries must not depend on planner statistics; the read-only role has a timeout

**What happened:** a test run hung. A tool query took more than 10 s (normally 0.05 s)
because the planner's statistics said the tables were empty: they had been analyzed during a
rolled-back seed. The views scoped booking lines with
`variation_id IN (SELECT id FROM copilot.product_variations)`. On a 1-row estimate, that
became a rescan of variations × products for every booking line.

**Fix:**
- The views now scope through **primary-key joins**, which stay index lookups whatever the
  estimates (verified with stale stats: 10 s+ → 0.08 s).
- The seed runs `ANALYZE` after its bulk load.
- `copilot_ro` has `statement_timeout = 5s`, so any future slow query fails fast as a tool
  error instead of hanging a chat.

A production database can hit the same stale-statistics state after a bulk import, so these
fixes matter there too.

## D7. One pinned "today"

Relative questions ("last 60 days", "next Saturday") depend on the date. `COPILOT_TODAY` pins
it for the demo, tests and evals, so expected answers don't drift. Blank means the real date
in Asia/Kolkata, like Rentque. The agent's system prompt and every date-relative tool read
the same `CopilotDeps.today`, so they cannot disagree.

## D8. A hand-built LangGraph graph

`agent → tools → agent` is built explicitly instead of with `create_react_agent`. Week 2 adds
a human-approval `interrupt` before draft actions, which is one extra node and edge here.
Week 1 keeps conversation memory in-process (`InMemorySaver`). Week 2 switches to a Postgres
checkpointer in the copilot's **own** database (never Rentque's).

The system prompt is rebuilt every turn from server-side data and never stored in the
conversation, so earlier messages cannot rewrite it.

## D9. No PII in logs, traces or evals

- **Tool outputs leave PII out by design.** Views have no phone/email columns, and tools
  return no customer names.
- **Logs:** everything logged goes through `PIIRedactingFilter`, which redacts phone numbers
  and emails in the final message and in exception text. Unexpected tool errors are logged
  (redacted) but never shown to the model.
- **Evals:** DeepEval telemetry is switched off in the runner. Demo data is fake: phones are
  `+91-00000-NNNNN`, emails use `.invalid`, and names come from hard-coded lists.

## D10. Evals measure the agent; unit tests measure the code

- **Unit tests** (`tests/`, pytest) are deterministic and need no API key. They cover the
  tools, the DB isolation, and the agent wiring, using a scripted fake model.
- **Evals** (`evals/`) run the real model and report four things:
  - tool-selection accuracy (right tools and right arguments; a branch counts as right if it
    *resolves* to the expected outlet, however it was named)
  - answer correctness, judged with DeepEval GEval against expected facts, plus exact
    forbidden-string checks for safety questions
  - latency
  - cost
- **Ground truth:** the facts come from **anchors** the seed plants (items in known states)
  or from seeded data read at authoring time. `tests/test_seed.py` pins the anchors, so a seed
  change that would invalidate the eval facts fails the unit tests first.
- **Known bias:** with Gemini judging Gemini, self-preference can inflate scores. The judge
  model is configurable (`JUDGE_MODEL`). Switching to a different provider is planned once a
  second key is available.

## D11. Profit (week 3)

**Profit for a period = rent collected − salaries − owner revenue-share settlements.**
`buying_price` is a capital cost and is excluded from monthly profit.

## D12. Policy documents (week 2)

The copilot gets its own small Postgres with pgvector for policy/FAQ documents, using hybrid
keyword + vector search and citing source snippets. No changes to Rentque's production
database.

## D13. Identity from Rentque (week 2)

The copilot API never accepts `shop_id` or an outlet from the client. Rentque's server calls
it with a short-lived signed token (shop_id, user_id, role, outlet). The API verifies the
signature and expiry, then builds the context with `TenantContext.from_claims()`, which
already rejects non-tenant roles. Week 1's CLI uses fixed demo identities instead.

## D14. First live rollout: the demo shop, inside Rentque's dashboard

**Decision (owner, 2026-12-06).** The copilot runs as its own Railway service
in Rentque's project, reachable only on the private network. Rentque's server
proxies `/api/copilot/chat`, signing a 2-minute token from the session
(D13). Only the shared demo shop sees the panel, and the copilot enforces the
same rule with `COPILOT_ALLOWED_SHOP_IDS`, so no real client's data reaches
the model in this phase.

**Production database access** is additive and was approved explicitly:
schema `copilot` (the views of D2) and role `copilot_ro` (read-only default,
5 s statement timeout, SELECT on those views only). `deploy/install_readonly.mjs`
does it in one transaction and refuses to run twice; it was rehearsed on a
fresh Postgres 17 built from Rentque's own migrations and demo seed.

**Model for the live demo:** `gemini-3.5-flash-lite` on the free tier. It
answered the end-to-end check in 2.4 s (vs ~12 s for `gemini-3.5-flash`).
The free tier allows ~20 model calls per day per model, so the demo
assistant runs out after a handful of questions and then says so politely.
Free-tier prompts may be used by Google to improve its products, which is
acceptable only because the demo shop's data is fictitious. Real tenants
require a billed key first.

**Known limits of this phase:** conversation memory and the per-user rate
limit live in process memory (one replica; lost on redeploy).
