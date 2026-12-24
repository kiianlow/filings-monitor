# Test plan

## How to run

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pyflakes *.py tests/*.py
python -m pytest
```

The **Tests** workflow runs the same three commands on every pull request, on every code change to `main`, and on demand. It reads no secrets and sends nothing.

## How the tests are isolated

Every test runs in a sandbox set up by `tests/conftest.py`:

- `state/` and `data/` are a temporary folder. The repo's real files are never written.
- The network is blocked. Any real request fails the test.
- Telegram is a fake that records what would have been sent, so tests assert on the exact message text.
- Nothing sleeps, so the suite takes about two seconds.

One test reads a real repo file on purpose: the earnings watchlist is checked against the committed `state/sec_companies.json`, so a ticker that stops being listed (a rename) fails the suite.

## What is covered

| File | Tests | Covers |
|---|---|---|
| `test_telegram.py` | 34 | message format, the chat-list header, the exact Telegram payload, retries, rate limits, plain-text fallback, the outbox, the outbox cap and expiry, a private message never in the outbox, token scrubbing, the channel check |
| `test_sec.py` | 105 | EDGAR discovery and paging, the retry queue, Form 4 decisions (thresholds, 10b5-1, amendments, watchlist, $10M override, missing ticker, share classes, holding change), clusters (dollar floor, cooldown, milestone), Form 144 ($100M), 13D/13G, ticker cleaning, name matching; names that matter (index lists, seed, monthly refresh, foreign list, famous filers, `MY_TICKERS` leaving the same public trace as an unlisted name, sealed cooldown); the "Why:" line; the 13D and 13G notes |
| `test_health.py` | 52 | heartbeat (limits, grace period, module errors, undelivered alerts, Telegram down, the outcomes job's window-time rule), NYSE holidays, market hours, state helpers, CSV pruning, the weekly send-once rule, Fear and Greed (only the shift) |
| `test_modules.py` | 91 | congress (row parsing on real filing layouts, page breaks, same-day trades, option tags, stocks and options only, famous members at any size, others from $250,001, only qualifying lines shown, retries, alert cap, year rollover, trade log upgrade), Trump (ticker resolution, OCR rows, aggregation, discovery fallback) |
| `test_outcomes.py` | 102 | event outcomes: tracked Forex Factory titles, calendar cache and refresh, a moved release, every message's exact text (CPI, PPI, jobs, Fed), reaction labels at the thresholds, waiting for BLS and for Yahoo, give-up after 3 hours, once per release and per month, the release time under every title, the other US figures (one message per release time, missing and late figures, backup source), every row within 32 characters, no message but Fear & Greed in the short form, BLS reference month and keys, the Fed statement and feed (including the 9 Dec 2026 page's encoding); earnings results: exact text, after hours, pre-market, weekend and unknown-time reports, Beat/Miss/In line, waiting and giving up, the daily read, the run budget, privacy (logs, state, outbox, sealed cache re-sealed every run) |
| `test_digests.py` | 23 | earnings and events: week selection, send once per week, `--force`, failure announced once, incomplete data, time zones, a blank line between days |
| `test_repo.py` | 53 | the rules in the README: workflow pins, every Action pinned to a commit, the heartbeat's cron run standing down after a clock run (its shell step runs against a fake `gh`), timeouts, commit steps that cannot fail a job, branch name passed through env, halts removed with its history kept, separate concurrency groups, pinned dependencies (yfinance only for outcomes), no credentials in the repo, the status contract, one writer per state file, the outcomes workflow |

Total: 460.

## Results, 18 Nov 2026

| Check | Result |
|---|---|
| `pyflakes` on all code and tests | Passed. 0 warnings (19 before the audit) |
| `pytest`, Python 3.11.18, macOS | Passed. 291 of 291 |
| Every module run end to end with the network blocked and Telegram unset, against a copy of the live `state/` and `data/` | Passed. No exceptions. `monitor.py heartbeat` exits 1, as designed, because Telegram is not configured |
| Old and new Telegram payloads compared for 7 message types (first pass, before the redesign) | Passed. Byte-identical |
| Card redesign: all 79 messages the suite produces compared with the previous layout | Passed. Every value present, valid Telegram HTML, no emoji inside a block, no block line over 32 characters |
| Congress parser, old and new, over 411 real House filings (second pass) | Passed. 3,458 trades unchanged, 36 tickers recovered, 11 amounts fixed, 263 previously dropped trades kept, none lost |
| Trump ticker resolution, old and new, over all 835 rows in `data/trump_trades.csv` | Passed. 807 unchanged, 28 changed, every change a correction or a newly resolved name, none lost |
| Cluster rule replayed over `data/buys.csv` | Passed. Replay of the old rule gives 191 alerts in 30 days against 188 actually logged; the new rule gives 106 |
| Tests workflow on GitHub (`ubuntu-24.04`) | Passed on every pull request #1 to #7; 291 of 291 on #7 |
| Live EDGAR, House Clerk, OGE, Nasdaq, CNN, earnings calendar and Telegram | Passed after deploy: Diagnostics and Filings Heartbeat green on 18 Nov; live runs of every module except the Monday digests green. See `CURRENT_STATE.md` |
| A real market-wide circuit breaker in the Nasdaq feed | Blocked. The last one was March 2020, so the feed's layout for it has never been observed. The handler is built not to depend on that layout |
| EDGAR feed paging (`start=`) against the live feed | Passed. Diagnostics on 18 Nov: `paging ... OK` |
| Monday digests live (send once, Kick.gs at 07:00 SGT) | Not executed yet. First run Mon 23 Nov 2026 |

## Results, 16 Dec 2026 (CONGRESS upgrade, branch `congress-upgrade`)

| Check | Result |
|---|---|
| `pyflakes` on all code and tests | Passed. 0 warnings |
| `pytest`, Python 3.11.18, macOS | Passed. 404 of 404 |
| Apps Script Node suite | Passed. 153 of 153 (options parity against Kiian's 16 Dec `Kick.gs`, Status.gs different from the 22 Nov file only in its first row, a winter and a summer week of 5-minute kicks with no warning and no stale row) |
| Real-data dry runs in a throwaway copy, nothing sent | Fear & Greed with the real level; this week's events digest; the 15 Dec PPI outcome (real forecast, BLS figure, ES=F move); the 9 Dec Fed, 10 Dec CPI and 4 Dec jobs outcomes (actuals only, their forecasts had left the feed); an earnings result from real Yahoo data, checked against Yahoo's bars by hand |
| Replay of `data/alerts.csv`, 16 Nov-15 Dec 2026 | 416 alerts sent under the old rules, 45 under the new (29 insider and sale alerts, 16 stakes unchanged) |
| Replay of `data/congress_trades.csv`, same month | 6 filings sent under the old rules, 2 under the new |
| BLS API, Fed feed, Yahoo through yfinance, Nasdaq quote and list, Wikipedia from GitHub's runners | Not executed. Reached from the owner's Mac only. First check: Diagnostics after the merge |

## What is not covered

- The PDF text extraction itself (`pdfplumber`, Tesseract). Tests start from extracted text.
- yfinance and Yahoo themselves. Tests start from the rows and bars they return. The real calls were tried in the dry runs only.
- Builds HQ reading the OUTCOMES row (Builds HQ is a separate project).
- The diagnostic print modes (`feeds`, `stakes`, `fng`, the `test` modes). They only print.
- The disabled Senate code path.
- GitHub Actions behaviour: cron timing, concurrency queues, the commit step's `git` commands. `test_repo.py` checks the workflow text, not a run.

## Adding a test

Every test runs in the `sandbox` (autouse: a temporary `state/` and `data/`, so no test can touch the real files). Use the `tg` fixture for anything that sends. Read delivered messages with `body_of(tg.texts[0])`, which also asserts the header and the bank emoji are there; `flat()` undoes block wrapping and `rows_of()` returns the block's lines. For a change to a threshold or filter, add a case that pins the new number and replay the committed CSVs before shipping.

## Apps Script

`Kick.gs`, `Status.gs`, `Core.gs`, `Config.gs` and `Setup.gs` are not in this repo. They have their own suite (Node, with stand-ins for the Google services; 70 tests on 18 Nov 2026, 140 with `json-mode.test.js` since 22 Nov 2026, 153 since 16 Dec 2026), including a parity test that drives the live and new `Kick.gs` through the same schedule and asserts the options scanner's kicks are identical, and `simulate.test.js`, a whole winter and summer week of ticks.
