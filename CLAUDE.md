# CLAUDE.md: SCOUT Filings Monitor ("CONGRESS" bot)

Project memory for Claude Code. Concise on purpose: details live in the files listed under **Documents**.

## What this is

A free, unattended, one-way Telegram alert bot for one person (Kiian, in Singapore). It reads public disclosure sources and posts filtered alerts to the private **SCOUT** channel, which it shares with other bots (OPTIONS, SNKRS, TCG). It never trades, has no commands and reads no Telegram messages. It is an awareness queue, not a trading signal.

Owner: not a developer. He deploys by merging pull requests on GitHub and by pasting whole files into the Google Apps Script editor. Give him full files, numbered steps, and a check he can see for each step. Plain language. Do not ask him technical questions you can answer from the code.

## Architecture

```
Apps Script "Filings monitor" (Google)          GitHub Actions (this repo, public)
  Kick.gs   every 5 min ── workflow_dispatch ──►  monitor.yml (always), outcomes.yml (06:00-20:00 New York,
            also kicks congress.yml every 30 min,   weekdays), congress.yml, earnings.yml / events.yml (Mon 07:00 SGT),
            the Monday digests, trump, the          trump.yml (daily 10:00 SGT), heartbeat.yml (every 6 h);
            heartbeat, and csp-scanner              every workflow also has a cron as a backup
  Status.gs SCOUT STATUS card (status link,       each run commits state/*.json and data/*.csv to main
            daily 09:00 if stale) + stamp endpoint + JSON mode for Builds HQ
        ▲ reads state/*.json from this repo                 │
        └──────────── Telegram SCOUT channel ◄───────────────┘
```

- **The repository is the database.** `state/` = JSON (seen lists, queues, health stamps, caches, outboxes). `data/` = CSV history. Each workflow commits only its own files (one writer per file).
- **GitHub cron drifts 5 to 60+ minutes**, so the Apps Script clock (`Kick.gs`) starts workflows on time; crons stay as backup.
- The Apps Script code is **not in this repo** (`Config.gs` holds the private chat id). Live project: "Filings monitor" in the kiianwanted Google account. The live copies are in Google Drive, Claude Builds, CONGRESS folder, `apps-script`: the two files marked LIVE with the newest date (23 Dec 2026), the 16 Dec 2026 copies as the rollback, and the Node simulation `sim.js`. Nothing about them is only on a Mac any more. The project itself stays in the kiianwanted Google account.

## Stack

Python 3.11 on `ubuntu-24.04` GitHub runners. `requests`, `pdfplumber`, `pytesseract` + `pdf2image` (OCR for Trump PDFs), exact pins in `requirements.txt`. `yfinance` (Yahoo, which refuses plain requests) only for outcomes.py, pinned in `requirements-outcomes.txt` and installed only by outcomes.yml and Diagnostics. Tests: `pytest`, `pyflakes` (`requirements-dev.txt`). Apps Script (V8). Telegram Bot API `sendMessage` (HTML mode).

## Files

| File | Responsibility |
|---|---|
| `monitor.py` | SEC EDGAR: Form 4 insider buys and clusters, Form 144, 13D/13G stakes, the names-that-matter filter and its monthly index lists, the "Why:" line; CNN Fear & Greed; the heartbeat. **Also the shared library**: `card()` and `short_message()` layouts, `telegram()` delivery with retries and per-module outbox, state helpers (`load_json`, `save_json`, `Ledger`, `stamp`, `due`), sealing for private state (`seal`, `unseal`, `secret_key`), `dmy()`, `money()`, NYSE calendar |
| `names_seed.py` | the S&P 500 and Nasdaq-100 member lists of 16 Dec 2026, used until the first monthly refresh |
| `outcomes.py` | event outcomes after the Fed, CPI, PPI and jobs releases and, since 24 Dec 2026, the other US figures on the Monday list (Forex Factory, BLS API, Fed feed, BEA feed, Yahoo's economic calendar, Yahoo ES=F); earnings results for `MY_TICKERS` (Yahoo via yfinance) |
| `congress.py` | House Clerk PTR index ZIP + PDFs (pdfplumber): one message per filing; `data/congress_trades.csv` |
| `trump.py` | OGE Form 278-T PDFs found via open-cabinet.org, downloaded only from `*.oge.gov`, OCR; `data/trump_trades.csv` |
| `earnings.py` | Monday digest: which of 107 large caps report this week (Nasdaq calendar, Finnhub fallback) |
| `events.py` | Monday digest: high-impact US economic events in Singapore time (Forex Factory JSON) |
| `tests/` | 460 pytest tests, network blocked, fake Telegram, every test sandboxed to a temp `state/` and `data/` (autouse fixture) |
| `.github/workflows/` | monitor, outcomes, congress, trump, earnings, events, heartbeat, diagnostics, tests |

## Data (repo-as-database)

| File | Writer | Holds |
|---|---|---|
| `state/seen.json`, `queue.json`, `first_seen.json`, `cluster_alerts.json`, `sec_companies.json`, `fear_greed.json`, `schedule.json`, `health.json`, `index_members.json` | monitor.yml | SEC seen keys (cap 20,000), retry queue, feed grace, cluster cooldowns (public names only), ticker map, F&G level, job timers, health stamps, S&P 500 and Nasdaq-100 lists (monthly) |
| `state/outcomes_state.json` | outcomes.yml | Forex Factory calendar copy, sent and given-up release keys, actual figures waiting to go out, `last_ok` read by Status.gs, the sealed earnings cache (`earnings`) |
| `state/halts_seen.json`, `halts_state.json` | none since 16 Dec 2026 | left from the removed halts module, no longer read |
| `state/congress_seen.json`, `congress_health.json`, `congress_retry.json` | congress.yml | seen filings, health, PDF retry counts |
| `state/trump_seen.json`, `trump_state.json` | trump.yml | seen documents, health |
| `state/earnings_state.json`, `events_state.json` | earnings.yml / events.yml | `sent_week` / `sent_at` (send once per week), failure flags |
| `state/outbox_<module>.json` | that module | undelivered messages, max 50, dropped after 48 h. Absent when empty. Never holds a `MY_TICKERS` message |
| `data/alerts.csv`, `buys.csv` | monitor.yml | every SEC alert (365 days), every insider buy (180 days) |
| `data/congress_trades.csv` | congress.yml | every parsed trade, last column `asset_type` (`ST`, `OP`, `GS`...) |
| `data/trump_trades.csv` | trump.yml | every equity row |
| `data/halts.csv` | none since 16 Dec 2026 | halts history up to 16 Dec 2026, kept |

## Configuration (names only, never values)

GitHub repository secrets: `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, `SEC_USER_AGENT` (required); `FINNHUB_KEY` (optional, set 24 Dec 2026: turns on the $300M market cap floor for insider buys and the earnings fallback); `MY_TICKERS` (optional, private: Kiian's holdings and watchlist, comma separated, read by monitor.yml and outcomes.yml; not set means no earnings results and no private names); `BLS_API_KEY` (optional: BLS limit 500 a day instead of 25). Env flag `SENATE_ENABLED` (off: the Senate site blocks GitHub). Apps Script Script Properties: `TELEGRAM_TOKEN`, `GH_DISPATCH_TOKEN` (fine-grained, Actions on filings-monitor and csp-scanner, no expiry by owner's choice), `STATUS_KEY`, `SPREADSHEET_ID`. Thresholds are named constants at the top of each module with a comment saying why (see README "dials").

## Messages

Every alert is built with `monitor.card()`, the same shape as the OPTIONS bot. Fear & Greed alone uses `monitor.short_message()` (Kiian, 16 Dec 2026): a bold title, a blank line, the shift. Do not use the short form for anything with more than one fact (D43; a test checks this). The card:
`<b>TITLE · TICKER</b> · PRIORITY` / plain subtitle / plaintext number block (32 wide, 11-char label column, wraps under its column) / optional `<b>Why:</b>` (insider buys) / optional `<b>Do:</b>` / `<i>note</i>` / short tappable link. `telegram()` adds the `CONGRESS` chat-list header and the 🏛️ tag. Apps Script messages use the `WARNINGS` header and 🩺.

## Conventions

- Dated comment next to every non-obvious change saying why ("Fixed 18 Nov 2026: ..."). Constants, not magic numbers.
- Fail visibly: a parse failure is reported, an unknown ticker stays blank (no guessing, no fuzzy tickers).
- Mark a filing/PDF/halt seen only after it was handled; a failed download goes back on the queue.
- Delivery is at-least-once: retries + outbox; a rare duplicate beats a lost alert.
- Messages: all times Singapore; dates `20 Nov`; no emoji inside a block; titles without emoji.
- Commits by Claude use the GitHub no-reply address. Never commit `state/` or `data/` (the workflows own them).

## Testing

```bash
pip install -r requirements.txt -r requirements-dev.txt
pip install -r requirements-outcomes.txt  # only for dry runs of outcomes.py
python -m pytest -q                      # 460 tests, ~1 s, no network
python -m pyflakes *.py tests/*.py       # prints nothing when clean
```
Read a sent message in a test with `body_of(tg.texts[0])`; `flat()` undoes block wrapping; `rows_of()` gives block lines. For a threshold or parser change, replay the committed CSVs (or real filings) old vs new before shipping. The Tests workflow runs pytest + pyflakes on every pull request. Apps Script: `sim.js` in the Drive folder above runs with plain Node and compares a new `Kick.gs` and `Status.gs` with the live ones over a simulated week of 5-minute ticks (9 checks, 23 Dec 2026).

## Deployment

- The repo is `kiianlow/filings-monitor` since 23 Dec 2026 (it was under kiianwanted-byte, and the old fork is deleted). Never create a repo or fork named filings-monitor under kiianwanted-byte: it kills GitHub's redirect.
- Python: branch in this repo → tests and pyflakes pass → merge to `main`, with the owner's go-ahead. `main` moves every few minutes with state commits, so fetch right before merging. A pull request also runs **Tests**; so does a push of code to `main`.
- Apps Script: owner pastes whole files (put one on his clipboard with `LANG=en_US.UTF-8 pbcopy < file`, then verify the saved copy by fingerprint). After any `Status.gs` change: Deploy > Manage deployments > pencil > **New version**. Never "New deployment" (new URL, SNKRS/TCG/STOCKS go stale silently). Never type code into the Apps Script editor (it auto-inserts characters). Then run `testStatusJson` (prints the JSON mode, posts nothing). Every new `Status.gs` keeps the JSON mode: Builds HQ reads it (`DEPLOYMENT.md`, "Status.gs JSON mode").
- After a Python deploy: watch the next Filings Monitor run; run **Diagnostics** and **Filings Heartbeat** by hand. After the 16 Dec 2026 upgrade also run **Event Outcomes** once by hand: it creates `state/outcomes_state.json`, which the OUTCOMES row of Status.gs reads.
- Full procedure, checks and rollback: `DEPLOYMENT.md`.

## Constraints (each has broken production before)

1. Free only; the repo stays **public** (Actions minutes). No paid APIs.
2. One writer per state/data file; separate concurrency groups; checkout uses `ref: ${{ github.ref_name }}` so a queued run starts from the newest state.
3. A failed state commit never fails a job (`continue-on-error`, rebase retries, `exit 0`).
4. Keep `ubuntu-24.04`, Python 3.11, and the workflow **file names** (Kick.gs dispatches by name). GitHub Actions are pinned to a commit SHA with the version in a comment (checkout v4.4.0, setup-python v5.6.0; owner's choice, done 23 Dec 2026). A test refuses a bare tag.
5. Status contract: `outcomes.py` writes `last_ok` to `state/outcomes_state.json` (the OUTCOMES row, which replaced HALTS on 16 Dec 2026), `monitor.py` writes ISO stamps to `state/health.json`; `Status.gs` reads both. Builds HQ reads the OUTCOMES, FILINGS and KICK rows for SCOUT CONGRESS.
6. `heartbeat.yml` on its cron stands down when a clock run went green in the last 6 h 5 min, so a problem is reported once per slot. Kick.gs must start it before :17 (it does, at :00). Heartbeat silent when healthy; a red heartbeat run means Telegram refused the bot (that red run is what emails the owner).
7. Every message keeps the CONGRESS header and 🏛️ tag, and buzzes (`disable_notification: false`). Every card keeps its plaintext block. Only Fear & Greed has no block, by Kiian's choice (16 Dec 2026). Event outcomes and earnings results are cards since 24 Dec 2026.
8. No token or key in code, docs or logs (`scrub()` redacts log lines). The chat id is private too.
9. `Kick.gs` is shared with STOCKS SCOUT (`csp-scanner`, once the OPTIONS bot): change its CSP block only together with that bot. On 23 Dec 2026 only two things in it changed: the repo owner, and the warning title (STOCKS KICK FAILED, was OPTIONS).
10. Never run or recreate the removed `setup()` / `deleteTriggers()`; use `checkTriggers` / `repairTriggers`.
11. Audit reports (incl. a security report) stay out of this public repo; they are in the owner's local `audit/` folder.
12. `MY_TICKERS` (Kiian's holdings and watchlist) never appears in code, tests, docs, commits, logs or state in the clear. A `MY_TICKERS`-only alert leaves the same public trace as a name nobody follows, never uses the outbox and logs no send attempt. The filings monitor stores nothing about those stocks. The earnings cache in `outcomes_state.json` is sealed (`monitor.seal`). Tests use made-up tickers. Keep tickers from his list out of comments and docs too.

## Open items (23 Dec 2026)

None for this repo. Settled: the 16 Dec 2026 upgrade is live, Builds HQ reads the OUTCOMES row, Diagnostics ran green. `BLS_API_KEY` is optional.

## Documents

| File | Read it for |
|---|---|
| `CURRENT_STATE.md` | what is deployed and verified right now |
| `PROJECT_HANDOVER.md` | history: original design, what the Nov 2026 audit found and changed |
| `DECISIONS.md` | why things are the way they are, and which decisions are open |
| `NEXT_STEPS.md` | what to do next, and what awaits the owner |
| `README.md` | overview, dials, how to run |
| `DEPLOYMENT.md` | deploy, verify, roll back, recover |
| `TEST_PLAN.md` | what is and is not tested |
| `CHANGELOG.md` | every change, newest first |

## INSTRUCTIONS FOR FUTURE CLAUDE CODE SESSIONS

Before making changes to this project:

1. Read CLAUDE.md.
2. Read CURRENT_STATE.md.
3. Read PROJECT_HANDOVER.md.
4. Review DECISIONS.md.
5. Check NEXT_STEPS.md.
6. Inspect the current Git status.
7. Verify the actual implementation before relying on documentation.

Treat the source code as the primary source of truth. If documentation conflicts with the implementation, identify the discrepancy and recommend an update.

Do not repeat completed work without a reason. Do not reverse previous architectural decisions without evaluating the original reasoning (DECISIONS.md).

Update the relevant documentation (this file, CURRENT_STATE.md, CHANGELOG.md, and the others where affected) whenever future development changes the project.
