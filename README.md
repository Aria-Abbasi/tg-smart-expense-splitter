# Smart Expense Splitter

A Telegram bot that turns a receipt photo into a fair group split. It reads the merchant, date,
line items, tax, and tip, lets every participant claim the items they shared, prorates tax and tip
to the cent, and reduces the resulting group debt to the fewest settlement transfers.

Built with Python 3.11+, aiogram 3, SQLite (WAL), Pillow/NumPy, optional Tesseract OCR, and
openpyxl. Every amount is stored as integer minor units; no floating point touches the ledger.

## The problem

Splitting a shared bill is easy until someone orders the expensive dish. Dividing the total by the
number of people overcharges the people who shared a starter; splitting every line by hand is slow
and error-prone; tax and tip are usually forgotten or rounded inconsistently. Group chats then carry
a tangle of "you owe me" messages that nobody can reconstruct a month later.

## The solution

1. Send a receipt photo to the bot, or paste the receipt text when a photo is unreadable.
2. Review the parsed receipt card. Totals that do not reconcile are flagged, never silently fixed.
3. Open the split wizard. Each member toggles the items they shared; the host can assign a page to a
   guest participant.
4. Tax and tip are prorated by item subtotal with largest-remainder rounding, so every participant's
   line, and the receipt, sum exactly.
5. Confirm the split. The bot posts one group expense, then `/balance` and `/settle` show net
   positions and the shortest set of transfers.

Budgets, monthly category reports, formatted Excel workbooks, and CSV archives keep the ledger useful
after the meal.

## Feature overview

- Receipt capture by photo or typed text, with an explicit manual fallback when OCR fails.
- Deterministic receipt parser: currency symbols, decimal commas, ISO and local dates, quantity lines,
  subtotal/tax/tip/total labels, and reconciliation warnings.
- Image preprocessing with EXIF orientation, grayscale, autocontrast, proportional downscaling, and a
  NumPy integral-image adaptive threshold.
- Multi-member inline split wizard, eight items per page, per-user claim persistence, aggregate sharer
  counts, guest participants, equal-split mode, and stale-callback protection.
- Exact-cent proportional allocation with largest-remainder rounding.
- Minimum-cash-flow settlement planning with an exact partition algorithm for up to 12 participants
  and a deterministic greedy fallback for larger groups.
- Group ledger commands for balances, payments, history, budgets, reports, and exports.
- XLSX workbooks with five formatted sheets and CSV ZIP archives delivered through Telegram.
- Allowlist middleware, per-chat data scoping, HTML escaping, structured JSON logs, and a graceful
  global error handler.
- Docker image with a non-root user, persistent volume, health check, and Tesseract English data.

## Architecture

```mermaid
flowchart LR
    U[Telegram user] --> API[Telegram Bot API]
    API --> D[aiogram Dispatcher]
    D --> M[Auth and membership middleware]
    M --> R[Command and callback routers]
    R --> W[Split wizard]
    R --> S[Receipt scanner service]
    S --> P[Pillow and NumPy preprocessing]
    P --> T[Tesseract OCR]
    T --> RP[Deterministic receipt parser]
    RP --> ST[(SQLite WAL)]
    W --> F[Split and money engine]
    F --> ST
    R --> DBT[Debt simplifier]
    DBT --> ST
    R --> REP[Report and export builder]
    REP --> X[XLSX / CSV]
    X --> API
    ST --> SCH[APScheduler budget sweep]
    SCH --> API
    H[Heartbeat file] --> HC[Container health check]
```

The dispatcher is assembled in `bot/factory.py`. Configuration, the store, the receipt scanner, and
the photo fetcher are injected into the dispatcher so tests can replace every external boundary.
Routers stay thin: parsing and validation live beside them, while split, ledger, budget, and report
logic live in `finance/` and persistence lives in `db/`.

## Split wizard state machine

```mermaid
stateDiagram-v2
    [*] --> waiting_photo: /newreceipt
    waiting_photo --> waiting_manual_text: image unreadable / OCR empty
    waiting_photo --> reviewing: receipt parsed and stored
    waiting_manual_text --> reviewing: pasted text parsed
    reviewing --> editing_totals: Edit totals
    editing_totals --> reviewing: four amounts or auto
    reviewing --> assigning: Choose sharers / /split
    assigning --> waiting_guest_name: Add guest
    waiting_guest_name --> assigning: guest saved
    assigning --> confirming: Finish split
    confirming --> assigning: Edit assignments
    confirming --> [*]: Confirm split
    reviewing --> [*]: Cancel receipt
```

`ReceiptFlow` owns `waiting_photo`, `waiting_manual_text`, `reviewing`, and `editing_totals`.
`SplitWizard` owns `assigning`, `confirming`, and `waiting_guest_name`. The wizard is intentionally
callback-driven: any registered member can toggle an item without holding a private chat state, while
host-only actions (mode changes, guest management, finalization) are checked against the receipt
creator on every callback.

## Repository layout

```
config.py                 Pydantic settings, lazy token validation, allowlist parsing
main.py                   Polling entrypoint, --check mode, heartbeat and scheduler lifecycle
bot/
  factory.py              Bot, dispatcher, router registration, command catalogue
  middlewares.py          Allowlist enforcement and actor/chat registration
  states.py               ReceiptFlow and SplitWizard FSM states
  keyboards.py            Inline keyboards and validated callback-data factories
  split_wizard.py         Multi-member assignment, guest flow, summary and confirmation
  rendering.py            Telegram-safe HTML cards and message chunking
  services.py             Photo download, OCR scanner, actor context, safe edits
  scheduler.py            UTC daily budget sweep
  health.py               Heartbeat writer and container health probe
  errors.py               Global error handler with a short reference id
  logging.py              JSON logs with secret redaction
  handlers/               start, receipts, finance, budgets, exports, fallback routers
ocr/
  preprocess.py           EXIF, grayscale, resize, adaptive threshold, temp PNG
  receipt_parser.py       Tesseract adapter and deterministic text parser
  models.py               Pydantic receipt and line-item models
finance/
  money.py                Decimal parsing, cent conversion, formatting, month helpers
  split.py                Largest-remainder allocation and receipt splitting
  debt_simplifier.py      Exact minimum-cash-flow planner and greedy fallback
  budgets.py              Threshold evaluation and alert de-duplication
  reports.py              XLSX workbook, CSV ZIP, report card, HTML chunking
  categories.py           Deterministic merchant and item keyword classifier
db/
  schema.sql              WAL-friendly schema, indexes, constraints, foreign keys
  models.py               Frozen domain records and UTC helpers
  store.py                Async repository, transactions, ledger and export queries
tests/                    110 offline tests with real aiogram updates and a fake session
fixtures/                 Small receipt text fixtures
```

## Bot commands

| Command | Purpose | Notes |
| --- | --- | --- |
| `/start` | Show the introduction and quick-action keyboard | Works in private chats and groups |
| `/help` | List every command and the receipt text format | Plain HTML card |
| `/newreceipt` | Start a receipt capture | Accepts a photo or pasted text |
| `/split <receipt_id>` | Open or review the split wizard | Draft, ready, finalized, and cancelled states are handled |
| `/cancel` | Abandon the current action | Cancels an owned draft or ready receipt |
| `/whoami` | Show Telegram and chat identifiers | Useful for allowlist setup |
| `/paid <amount> [note]` | Record a group expense you paid | Splits equally across registered chat members |
| `/balance` | Show net positions for this chat | Always sums to zero |
| `/settle` | Show the minimum-transfer settlement plan | Replaces stale pending transfers |
| `/history [page]` | Browse recent receipts | Five per page with Prev/Next buttons |
| `/budget <category> <amount>` | Set or update a monthly category cap | Use `off` to remove it |
| `/report [YYYY-MM]` | Monthly totals, top categories, budget status | Chunked below Telegram's message limit |
| `/export xlsx\|csv [YYYY-MM]` | Download a formatted workbook or CSV ZIP | Delivered as a Telegram document |

## Inline buttons and callback data

Callback payloads use compact aiogram `CallbackData` factories with explicit prefixes. Every handler
resolves the receipt through the acting chat and checks ownership or draft status before writing.

| Button | Callback prefix and action | Effect |
| --- | --- | --- |
| New receipt | `rc:new` | Enters the photo-capture state |
| Choose sharers | `rc:confirm` | Opens the split wizard or the existing summary |
| Use item totals | `rc:recalc` | Rebuilds subtotal and total from line items |
| Edit totals | `rc:edit` | Asks for `subtotal tax tip total` |
| Category | `rc:cat` / `rc:setcat` | Opens and applies the keyword category picker |
| Cancel receipt | `rc:cancel` | Cancels a draft or ready receipt |
| Refresh card | `rc:open` | Re-renders the receipt card |
| Download XLSX / CSV ZIP | `rc:export` | Builds and sends the selected export |
| Item toggle | `wz:set` | Adds or removes the caller's claim on one item |
| Prev / Next | `wz:page` | Moves one page, clamped to valid bounds |
| Select all / Clear | `wz:all` / `wz:none` | Applies to every item on the receipt |
| Assign page to me | `wz:me` | Claims every item on the visible page |
| Members | `wz:members` | Shows participants and aggregate item counts |
| Add guest | `wz:guestadd` | Asks for a one-receipt guest name |
| Assign items for guest | `wz:pm` | Host-only guest assignment view |
| Mode: items / equal | `wz:mode` | Switches the whole-receipt split mode |
| Finish split | `wz:done` | Rejects unassigned items, stores allocations, shows the summary |
| Edit assignments | `wz:edit` | Reopens a ready split |
| Confirm split | `wz:confirm` | Finalizes and posts the group expense |
| Cancel split | `wz:cancel` | Host cancels the draft or ready split from the summary |
| History pages | `hi:page` | Paginates the receipt history |
| Mark paid | `st:paid` | Debtor or creditor marks a settlement paid |

Stale and malformed payloads fall through to a dedicated callback handler that answers with a short
explanation instead of failing silently.

## Money and rounding

All amounts are integer cents. Input strings are parsed with `Decimal`, never `float`, then converted
once with half-up rounding at the boundary. The database schema uses `INTEGER NOT NULL CHECK (>= 0)`
for money columns and stores no floating-point values. Formatting reads cents back through `Decimal`.

Proportional allocation uses the largest-remainder method:

1. Compute each participant's floor share: `total * weight // sum(weights)`.
2. Distribute the remaining cents one at a time to the largest fractional remainders, breaking ties
   by participant order.
3. Verify that the result sums exactly to the requested amount.

Example: allocate a 2.23 tax across item subtotals of 9.00, 4.25, and 11.50. The floors are 81, 38,
and 103 cents (222 total); the remaining cent goes to the largest remainder, producing 81, 38, and
104 cents. The same routine is used for tax, tip, item shares, and equal splits.

Item mode splits each item equally among its sharers, sums each participant's item subtotal, then
prorates tax and tip against those subtotals. If every subtotal is zero the weights fall back to an
equal split. Equal mode divides the whole receipt equally. In both modes a final assertion checks that
all participant totals equal the receipt total.

## Debt simplification

`finance/debt_simplifier.py` converts the ledger into net balances, discards zero rows, and requires
the vector to sum to zero. For groups of up to 12 participants it computes a maximum-cardinality
partition of zero-sum subsets with bitmask dynamic programming. Each subset of size `k` settles in
`k - 1` transfers, which is the provable minimum, so maximizing the number of zero-sum groups
minimizes the total transfer count. Each group is then settled with a deterministic largest-debtor /
largest-creditor pass. Larger groups use that greedy pass directly. Results are sorted by debtor,
creditor, and amount, and the planner verifies that no self-transfer, non-positive amount, or residual
cent remains.

Example balances: A +60.00, B +40.00, C -30.00, D -40.00, E -30.00.

```
Partition: {A, C, E} and {B, D}
Transfers: C pays A 30.00
           E pays A 30.00
           D pays B 40.00
Total: 3 transfers instead of a naive 4
```

The simplified count is reported alongside the original balance count, and `/settle` stores pending
transfers so either party can mark one paid.

## Receipt OCR and parsing

The photo handler downloads the largest Telegram photo variant, enforces `RECEIPT_MAX_BYTES`, and
runs preprocessing and Tesseract in a worker thread. Preprocessing applies EXIF orientation, converts
to grayscale, autocontrasts, downscales so the longest edge is at most `OCR_MAX_IMAGE_DIMENSION`, and
binarizes with a NumPy integral-image mean threshold. The binary image is written to a private
temporary PNG, OCR runs, and the file is removed.

The parser is deterministic and pure, so the same text always produces the same draft. It recognises
ISO dates, slash dates, and month-name dates, common currency symbols and ISO codes, quantity lines
such as `2 x Latte 9.00`, unit prices after `@`, decimal commas, and labeled subtotal, tax, tip, and
total lines. Missing values are reported as issues: missing tax becomes zero, a missing subtotal falls
back to the item sum, and a missing total is derived. A printed total is never rewritten. Mismatches
between item sum and subtotal, or between subtotal plus tax and tip and the total, become blocking
issues on the receipt card.

When Tesseract is unavailable, the image cannot be decoded, or OCR returns no text, the user is
offered a clear next step: send a sharper photo or paste the lines. Pasted text goes through the same
parser. Nothing is persisted when parsing fails, which keeps malformed drafts out of the ledger.

OCR limitations are real: handwriting, crumpled or low-contrast paper, unusual fonts, non-Latin
scripts without the matching Tesseract language pack, and receipts that print modifiers on separate
lines can all reduce accuracy. The review card and manual totals editor are the supported correction
path. No external classification service is used.

## Data model

| Table | Contents |
| --- | --- |
| `users` | Telegram user id, username, display name, timestamps |
| `chats` | Chat id, type, title |
| `chat_members` | Membership and display name per chat |
| `receipts` | Merchant, date, currency, totals, status, mode, source, parse issues |
| `receipt_items` | Position, name, quantity in milli-units, unit price, line total |
| `participants` | Receipt member or guest, responsible host for guests |
| `item_shares` | Per-item, per-participant claim rows |
| `split_allocations` | Stored subtotal, tax, tip, and total per participant |
| `expenses` | Group ledger entry, payer, category, date, receipt link |
| `expense_shares` | Amount owed by each user for an expense |
| `budgets` | Monthly category caps per chat |
| `budget_alerts` | De-duplicated 80 percent and 100 percent alerts |
| `settlements` | Pending or paid transfers between two members |
| `export_jobs` | Export audit trail with row count and status |

Categories are a fixed nine-slug catalog in `finance/categories.py`; the slug is stored on receipts,
expenses, and budgets rather than duplicated into a lookup table. This keeps classification
reproducible and avoids a join on every report.

Every receipt, item, share, allocation, expense, budget, and settlement is keyed by `chat_id` or by a
receipt that is itself chat-scoped. Foreign keys are enabled on every connection. The schema script is
idempotent and records its version in `schema_migrations`; startup can be repeated safely. WAL mode,
a five-second busy timeout, and `synchronous=NORMAL` keep concurrent reads responsive.

## Security and privacy

- `ALLOWED_USER_IDS` is optional; when set, the middleware rejects every other user before a handler
  runs. Unauthorized callbacks receive an alert, and unauthorized private messages receive one refusal.
- Every receipt and wizard callback re-loads the receipt through `get_receipt_for_chat`; a receipt id
  from another chat cannot be used. History and settlement callbacks filter by the acting chat. Host-only
  actions compare the stored creator id with the acting user id.
- SQL is parameterized. The only interpolated SQL fragments are internally generated comma-separated
  parameter marks.
- No shell commands, subprocess calls, or dynamic module loading are used by the application.
- User names, notes, merchant names, item names, and report titles are HTML-escaped before rendering.
- Logs are structured JSON and never include receipt text, raw amounts, tokens, or file contents. The
  bot token is registered as a redaction secret at startup.
- Receipt downloads are bounded by size and dimensions; OCR files are private temporary files that are
  removed immediately. Export files are staged in `EXPORT_DIR` and deleted after Telegram accepts them.
- The container runs as a non-root user with a single writable data volume.

The bot stores the minimum needed to operate: Telegram ids, display names, receipt and ledger data,
and export audit rows. There is no analytics service, no external database, and no outbound HTTP other
than the Telegram Bot API. Operators should back up the SQLite volume and treat it as financial data.

## Quickstart

Requirements: Python 3.11 or 3.12 and a Telegram bot token from @BotFather.

```bash
git clone https://github.com/Aria-Abbasi/tg-smart-expense-splitter.git
cd tg-smart-expense-splitter
make install
cp .env.example .env
# set BOT_TOKEN in .env; ALLOWED_USER_IDS is optional
make check
make test
make run
```

Without `make`:

```bash
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -e ".[dev]"
cp .env.example .env
python main.py --check
python main.py
```

`--check` validates settings, creates the database directory, initializes the schema, and prints a JSON
report without contacting Telegram. Polling starts only when `BOT_TOKEN` is present.

### Docker

```bash
cp .env.example .env
# set BOT_TOKEN
docker compose up --build -d
docker compose logs -f bot
```

The image installs Tesseract with English data, runs as uid 10001, mounts the `expense-data` volume at
`/data`, and uses `python -m bot.health` as its health check. The health probe verifies that the
database has a schema and that the heartbeat file is recent; a running process refreshes it every 30
seconds. Stop the stack with `docker compose down` (the named volume survives).

## Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `BOT_TOKEN` | empty | BotFather token; required to start polling |
| `ALLOWED_USER_IDS` | empty | Comma- or space-separated Telegram user ids; empty allows everyone |
| `DATABASE_PATH` | `data/expenses.db` | SQLite file; parent directories are created |
| `EXPORT_DIR` | `data/exports` | Staging directory for generated exports |
| `LOG_LEVEL` | `INFO` | DEBUG, INFO, WARNING, ERROR, or CRITICAL |
| `DEFAULT_CURRENCY` | `USD` | USD, EUR, GBP, CAD, AUD, INR, or JPY |
| `OCR_LANGUAGES` | `eng` | Tesseract language codes, comma separated |
| `OCR_PSM` | `6` | Tesseract page segmentation mode, 3 through 13 |
| `OCR_MAX_IMAGE_DIMENSION` | `1800` | Longest image edge before OCR, 600 through 4000 |
| `RECEIPT_MAX_BYTES` | `8000000` | Hard limit for a downloaded receipt photo |
| `TELEGRAM_REQUEST_TIMEOUT` | `30` | Bot API request timeout in seconds |
| `SCHEDULER_ENABLED` | `true` | Enable the daily budget sweep |
| `BUDGET_ALERT_HOUR_UTC` | `9` | UTC hour for the daily sweep, 0 through 23 |
| `HEARTBEAT_PATH` | `data/heartbeat.json` | Liveness file read by the health check |
| `HEARTBEAT_INTERVAL_SECONDS` | `30` | Heartbeat refresh interval, at least 5 seconds |

## Tests and quality checks

```bash
python -m pytest -q
python -m ruff check .
python -m compileall -q config.py main.py bot db ocr finance
```

The suite contains 110 tests, and every one runs and passes. It covers the receipt parser
(normal, decimal comma, missing tax, mismatched totals, OCR failure), preprocessing output, largest
remainder and equal splits, unassigned item rejection, the five-participant exact planner, XLSX and
CSV contents, budget thresholds and aggregation, scheduler wiring and sweep de-duplication,
authorization rejection, split wizard pagination, toggles, guests, duplicate confirmation,
cross-chat callbacks, and handler-level export delivery. There are no conditionally disabled tests
and no external services are required.

Tests construct real aiogram `Update`, `Message`, and `CallbackQuery` objects, dispatch them through
the production dispatcher, and use an in-memory Bot session that records every outbound Telegram
method. Tesseract, file downloads, and the Bot API are fully mocked; the suite runs offline without
root, Docker, or a live token. `make test` and `make lint` use the local `.venv` and are the same
commands CI runs on Python 3.11 and 3.12.

## Operations

- **Single writer.** SQLite in WAL mode supports this workload well, but run one bot process per
  database file. A horizontally scaled deployment would need a PostgreSQL repository.
- **Backups.** Snapshot the data volume, or run `sqlite3 expenses.db ".backup backup.db"` while the bot
  is idle. The WAL and shared-memory files belong to the same backup set.
- **Health.** The container health check reports the database schema and heartbeat independently.
  Inspect it with `docker inspect --format '{{json .State.Health}}' <container>`.
- **Scheduler.** The APScheduler job runs daily at `BUDGET_ALERT_HOUR_UTC`, uses UTC, coalesces missed
  runs, and allows one instance. Alert rows make each threshold fire once per chat, category, and month.
- **Logs.** JSON lines go to stderr and the container's rotated json-file driver. The bot token is
  redacted automatically; other secrets should never be placed in settings or notes.
- **Currency.** A chat's ledger is reported in `DEFAULT_CURRENCY`; receipts may be stored in another
  supported currency but are not converted. Budgets and balances are evaluated per configured currency.
- **Time.** Timestamps are stored and rendered in UTC. Receipt dates are calendar dates and are not
  shifted by timezone conversion.

## Design decisions and limitations

- The parser is intentionally deterministic. It will not guess a tip percentage, invent a tax line, or
  silently repair a mismatched total; the review card and totals editor exist for that.
- The wizard supports member self-claiming and host-managed guests. A host cannot claim items on
  behalf of another registered member, which keeps one person's choices from clobbering another's.
- Guest shares are charged to the host who added the guest for the purposes of group balances, while
  the split summary still shows the guest's own line.
- Finalization is idempotent: a duplicated Confirm callback returns the original expense instead of
  posting a second one. Receipt edits are restricted to drafts.
- The exact settlement planner is exponential in the participant count and is capped at 12. Above
  that cap the deterministic greedy planner is used; both guarantee a zero-sum residue.
- OCR quality depends on the image and installed language data. The Docker image includes English;
  add other Tesseract packs to the image when needed.
- SQLite is the supported persistence backend. The repository is structured so a PostgreSQL
  implementation could replace `Store`, but no PostgreSQL adapter ships in this version.
- There is no web dashboard or public API; the product is the Telegram bot.
- The export snapshots completed receipts and paid settlements for the selected month. Pending
  settlements are intentionally excluded from the workbook's Settlements sheet.

## License

MIT. See [LICENSE](LICENSE).
