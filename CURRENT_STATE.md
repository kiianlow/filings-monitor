# Current state

## 24 Dec 2026: every alert is a card again

On branch `claude/congress-message-style`, not live until merged. Event results, earnings results and the "no official figure" notice use the same card as every other alert (D43). Fear & Greed is unchanged. Tests: 460 of 460 Python, `pyflakes` clean. Not yet seen in Telegram: the first real US release after the merge is the check.

## 23 Dec 2026: moved to kiianlow

The repo moved from `kiianwanted-byte/filings-monitor` to `kiianlow/filings-monitor` on 23 Dec 2026 by GitHub's transfer. History, pull requests and secrets came along, and old links redirect. It stays public. The Apps Script project "Filings monitor" stays in the kiianwanted Google account, with a new `GH_DISPATCH_TOKEN` made by kiianlow.

| Change | Where |
|---|---|
| Trump and the heartbeat start from the clock, their crons are the backup | `Kick.gs`, `heartbeat.yml`, `trump.yml` |
| The heartbeat's cron run stands down after a green clock run | `heartbeat.yml`, tests |
| Every GitHub Action pinned to a commit | all workflows, test |
| Status row CSP is now STOCKS, warning is now STOCKS KICK FAILED | `Status.gs`, `Kick.gs` |

Tests: 420 of 420 Python, `pyflakes` clean, 9 of 9 in the Apps Script simulation.

## 16 Dec 2026: CONGRESS upgrade live

Live since 16 Dec 2026, Singapore late morning. Pull request #10 (one commit, `upgrade`) merged by Kiian at 02:50 UTC (merge `38445dc91`); Tests green on the pull request and on `main`. Kiian added the `MY_TICKERS` secret. Event Outcomes run by hand: green, created `state/outcomes_state.json`, and sent the 15 Dec PPI outcome (late, with its Released line). Diagnostics run by hand: green, and every line of "Event outcomes connectivity" said OK from GitHub's machines (Forex Factory, BLS API v1 without a key, Fed feed, Yahoo ES=F, earnings dates); earnings connectivity found MU and NKE reporting 17 Dec. Kiian pasted the new `Kick.gs` (578 lines) and `Status.gs` (683 lines), deployed `Status.gs` as a new version, and reported `checkTriggers`, `testKick` (monitor.yml and outcomes.yml 204) and `testStatusJson` (six rows, OUTCOMES first, none stale) all correct. Not yet seen live: a scheduled outcome (next tracked release: jobs report, 8 Jan 2027), an earnings result (MU, 17 Dec after the US close), a Fear & Greed shift in the new format, and the next Monday digest (21 Dec). Builds HQ still maps SCOUT CONGRESS to the old HALTS row until its next release.

| Feature | Status | Evidence |
|---|---|---|
| Fear & Greed: only the shift | Built, tested, live 16 Dec 2026 | tests; dry run with the real level (Extreme Fear, 22.1) |
| Events digest: blank line between days | Built, tested, live 16 Dec 2026 | tests; dry run of this week's real feed |
| Event outcomes (Fed, CPI, PPI, jobs) | Built, tested, live 16 Dec 2026 | tests; dry runs with real data: 15 Dec PPI (real forecast, BLS, ES=F), 9 Dec Fed, 10 Dec CPI, 4 Dec jobs. Sources reached from the owner's Mac only |
| Results for the other US figures (Core PCE, GDP, retail sales, ISM, ADP, claims, job openings, wage costs, durable goods, sentiment) | Built, tested, live 24 Dec 2026 | tests; dry runs from GitHub with real data: 23 Dec (Core PCE, GDP, claims, durable goods in one message), 16 Dec retail sales, 18 Dec consumer sentiment, 8 Dec job openings, 30 Oct wage costs, and 15 Dec PPI with the BLS switched off. ISM and ADP: only the names were checked, no release was in Yahoo's calendar yet. How fast Yahoo shows a figure is not measured yet |
| Earnings results for `MY_TICKERS` | Built, tested, live 16 Dec 2026 | tests; dry run against real Yahoo data |
| Names that matter, Form 144 at $100M | Built, tested, live 16 Dec 2026 | tests; 30-day replay: 416 alerts become 45 |
| "Why:" line on insider buys | Built, tested, live 16 Dec 2026 | tests; replay lines in the owner's scratch folder |
| Congress: famous members any size, others $250,001+, stocks only | Built, tested, live 16 Dec 2026 | tests; 30-day replay: 6 filings become 2 |
| Trading halts removed | Built, live 16 Dec 2026 | tests; halts.py and halts.yml deleted, merged 16 Dec 2026 (pull request #10) |
| Kick.gs (outcomes kick) and Status.gs (OUTCOMES row) | Built, tested in Node, pasted 16 Dec 2026 | 153 of 153 Node tests, a simulated winter and summer week |

Tests on the branch: 404 of 404 Python, `pyflakes` clean, 153 of 153 Apps Script. Four fresh-eyes review rounds found eighteen problems. All are fixed with tests (CHANGELOG, 16 Dec 2026). The fixes of the fourth round were not reviewed again.

Known limits of the new parts: outcome messages arrive about 25 minutes after a release (Yahoo's futures data is about 10 minutes behind). A private (`MY_TICKERS`-only) message that Telegram refuses is not kept for later. Core PPI is taken as final demand less foods and energy (not checkable against the BLS page, which refuses scripts).

The rest of this file describes the 18 Nov 2026 release, which the 16 Dec 2026 upgrade builds on.


"Verified" below means seen working in a live run or proven by a test result named here. Everything else is marked unverified.

## Version

No version number. The release is "audit + redesign, 18 Nov 2026": pull requests #1 to #7 merged into `main`, last code merge `fbd9ba28d` (PR #7, 07:32 UTC). `main` moves on every few minutes with the bots' own `state:` / `halts:` / `congress:` commits; those never contain code. Apps Script "Filings monitor" deployment: **Version 10** (15:40 SGT).

## Architecture

GitHub Actions (this public repo, Python 3.11, ubuntu-24.04) + repo as database (`state/`, `data/`) + Google Apps Script clock and status card + Telegram SCOUT channel. See `CLAUDE.md`.

## Features and their status

| Feature | Status | Evidence |
|---|---|---|
| Form 4 insider buys, clusters, watchlist buys | Code verified by tests; live runs green | 291 tests; Filings Monitor runs green after every merge (last checked 07:36 UTC); no buy alert observed live since the redesign |
| EDGAR feed paging | **Verified live** | Diagnostics 18 Nov: `paging ... OK` |
| Form 144 sell notices, 13D/13G watchlist stakes | Tests only | no live alert observed since the changes |
| Fear & Greed level change | Tests only | |
| Trading halts T1/H10, market-wide circuit breakers | **Removed 16 Dec 2026** (merged 16 Dec 2026, pull request #10) | Kiian found them no help. `data/halts.csv` (568 rows) stays as history |
| Congress filings (House) | Live runs green; parser verified on 411 real filings | congress runs 05:51 and 06:21 UTC (kicked by Kick.gs), nothing new to send |
| Congress options labels, `asset_type` column | Verified on real filings (replay); header upgrade verified live | `data/congress_trades.csv` header has `asset_type`, rows byte-identical |
| Trump 278-T | Live run green | manual run 06:32 UTC, nothing new |
| Monday earnings and events digests | **Verified live**: Kiian confirmed the Monday digests arrive (8 Dec 2026) | send-once and week logic tested; first live run Mon 23 Nov 07:00 SGT |
| Heartbeat (12 h / 48 h limits, Telegram check) | **Verified live** | manual run 18 Nov: "10 checks healthy", Telegram check passed |
| Telegram retries and outbox | Tests only | not triggered live |
| Card message layout (Python alerts) | Verified in tests | all 79 test messages compared with the old layout: every value present, valid HTML, no emoji in blocks, block lines ≤ 32. **Not yet seen on the owner's phone** |
| SCOUT STATUS card (Apps Script, card layout) | **Verified live** | Version 10 doGet 15:41 SGT completed; owner confirmed the card arrived |
| Status JSON mode for Builds HQ (`&format=json`, posts nothing) | **Verified live** | owner deployed it on 22 Nov 2026 as a new version of the same deployment and checked the JSON answer; Builds HQ reads it for its SCOUT dots. The status link message was unpinned on 23 Nov 2026 and stays in the channel history |
| Kick.gs: filings, outcomes (06:00-20:00 New York on weekdays, since 16 Dec 2026; halts until then), congress (30 min), CSP, Monday digests | Filings/congress/CSP kicks **verified live** (executions completed every 5 min, congress dispatched 05:51 and 06:21 UTC); Monday digest kicks unverified until 23 Nov | |
| Senate trades | Disabled | the Senate site blocks GitHub |

## Integrations

| Service | Status |
|---|---|
| SEC EDGAR (atom feed, filing index, XML) | working (live runs, Diagnostics) |
| Nasdaq Trader halts RSS (no longer read since 16 Dec 2026) | working, with occasional bot-check pages (about 1 in 80 runs) |
| House Clerk index ZIP and PDFs | working (Diagnostics: 473 PTRs in the 2026 index) |
| open-cabinet.org index → OGE PDFs | working (Diagnostics: 20 documents) |
| CNN Fear & Greed | working (Diagnostics) |
| Nasdaq earnings calendar | times out from GitHub since 20 Dec 2026 (Diagnostics, checked again 24 Dec). Finnhub takes over |
| Forex Factory weekly JSON | this week working; next week 404 until it is published (normal) |
| Telegram Bot API | working (heartbeat check, status card) |
| Finnhub | key set by Kiian 24 Dec 2026, answers (Diagnostics) |

## Database (repo files)

All files in the `CLAUDE.md` table exist except `data/halts.csv` (first new halt) and `state/outbox_*.json` / `state/congress_retry.json` (only when needed). `state/earnings_state.json` and `events_state.json` are still in the pre-audit format (no `sent_week`); the first Monday run writes the new keys.

## Dependencies

`requests==2.34.2`, `pdfplumber==0.11.10`, `pytesseract==0.3.13`, `pdf2image==1.17.0`; dev `pytest==9.2.0`, `pyflakes==4.1.0`. Transitive packages float. Tesseract and poppler are installed by `trump.yml` and `diagnostics.yml`.

## Configuration required

GitHub secrets `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, `SEC_USER_AGENT` (set). Apps Script Script Properties `TELEGRAM_TOKEN`, `GH_DISPATCH_TOKEN`, `STATUS_KEY`, `SPREADSHEET_ID` (set; the token was checked identical to the old in-code copy before `Config.gs` was replaced). Triggers: `kickFilings` (5 min) and `scoutStatusDaily` (daily), once each (checked).

## Tests

| Suite | Result |
|---|---|
| `python -m pytest` (291) | Passed 291/291 locally (macOS, Python 3.11.18) and on GitHub (PR #7 Tests run) |
| `pyflakes *.py tests/*.py` | clean |
| Apps Script Node suite (70, owner's local folder) | Passed 70/70, including the options-scanner parity test |
| Apps Script Node suite with the JSON-mode tests (140, owner's local folder, 22 Nov 2026) | Passed 140/140 |

## Deployment

Python: merged and running. Apps Script: Core, Status, Kick, Setup, Config pasted and verified by fingerprint against the tested files; `Halts.gs` deleted; Version 10 deployed. Owner settings: failed-workflow emails on, private commit email on (checked).

## Outstanding bugs

None known.

## Known limitations

- GitHub cron drifts; Kick.gs covers monitor, outcomes (06:00-20:00 New York on weekdays), congress, the digests (halts until 16 Dec 2026). Trump (daily) and the heartbeat (every 6 h) are started by Kick.gs too since 23 Dec 2026.
- (Until 16 Dec 2026) Nasdaq's bot filter blocks about 1 in 80 halts runs; that halt arrives one run (about 5 minutes) late.
- A Telegram read timeout is retried and can duplicate a message (accepted, D3).
- Congress: scanned or handwritten PTRs cannot be read; they are announced as "OPEN MANUALLY". Options detail (strike, expiry) is not extracted.
- Trump PDFs are OCR'd; ticker resolution covers the names seen so far (aliases in `trump.py`).
- Form 4 holding change is approximate on joint filings.
- 13D/13G alerts are watchlist-only; no market cap floor. Insider buys do have one since 24 Dec 2026: a company under $300M is dropped and gets no row in `alerts.csv` (`buys.csv` keeps it).
- Repo history grows by about 290 commits a day.
- Card width 32 is the OPTIONS bot's choice, not measured on the owner's phone.

## Incomplete features

None in progress. Optional ideas are in `NEXT_STEPS.md`.

## Git state at handover

- Branch `main` on `kiianwanted-byte/filings-monitor` (`kiianlow/filings-monitor` since 23 Dec 2026). Last code merge `fbd9ba28d` (PR #7). Later commits on `main` are the bots' state commits.
- Important commits (merges of PRs #1 to #7): `d2679b829` audit and upgrade, `e1186e8df` halts bot-check retry, `72898c3cc` independent-review fixes, `bd52c983f` gentler halts retry, `c34bb10a7` second-review fixes, `197c9efd2` tidier boxes, `fbd9ba28d` card redesign.
- This handover (CLAUDE.md, CURRENT_STATE.md, PROJECT_HANDOVER.md, DECISIONS.md, NEXT_STEPS.md, and edits to README.md, TEST_PLAN.md, DEPLOYMENT.md) is a docs-only change made after `fbd9ba28d`; check `git log` for whether it has been merged.
- No other uncommitted work was left in the owner's local clone.
