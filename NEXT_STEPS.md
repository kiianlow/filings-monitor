# Next steps

Nothing critical is open. Do not implement the optional items below unless the owner asks.

## 0. The 16 Dec 2026 upgrade (live since 16 Dec 2026)

| When | Do or check | Who |
|---|---|---|
| Go live | Done 16 Dec 2026: pull request #10 merged, `MY_TICKERS` added, Event Outcomes and Diagnostics green, `Kick.gs` and `Status.gs` pasted (New version), checkTriggers, testKick and testStatusJson correct | Kiian, done |
| Same release | Builds HQ: SCOUT CONGRESS reads OUTCOMES instead of HALTS, by the `stale` field | Claude, with the DROPS release |
| Day of the merge | Done 16 Dec 2026: Diagnostics, "Event outcomes connectivity", every source OK from GitHub (Forex Factory, BLS v1, Fed feed, Yahoo ES=F, earnings dates). Nasdaq and Wikipedia list refreshes are seen on the first monthly refresh | done |
| Next CPI, PPI, jobs or Fed release (first: jobs report, Fri 8 Jan 2027, 21:30 SGT) | the outcome message arrives about 25 minutes after, once | Kiian watches |
| Next earnings of a stock on `MY_TICKERS` (one reports 17 Dec after the US close) | one `EARNINGS · TICKER` message | Kiian watches |
| First month | insider and sale alerts about 30 a month (replay: 29 for 16 Nov-15 Dec). Tune `FOREIGN_NAMES` or `FORM144_MIN_VALUE` only if Kiian asks | Kiian |
| Any time | optional `BLS_API_KEY` | Kiian |
| Any time | delete `state/halts_seen.json` and `state/halts_state.json` on GitHub if wanted (no longer read; code commits never touch `state/`) | Kiian, optional |


## 1. Watch (no code)

| When | Check | If wrong |
|---|---|---|
| Next alerts after 18 Nov | the card layout reads well on the owner's phone (no awkward wrapping) | lower or raise `CARD_WIDTH` in `monitor.py` (the OPTIONS bot uses 32) |
| Mon 23 Nov, 07:00 SGT | both digests arrive once each; `state/earnings_state.json` and `events_state.json` gain `sent_week` | read the earnings/events workflow logs and `kick_weekly:*` Script Properties |
| Ongoing | heartbeat stays silent; no failed-workflow emails | Diagnostics, then `DEPLOYMENT.md` recovery table |

## 2. After about 30 days of data (owner decisions)

| Task | Depends on | Decision by |
|---|---|---|
| Review alert volume by type in `data/alerts.csv`; adjust `CLUSTER_MIN_TOTAL` if wanted | 30 days of alerts | owner (said he will adjust it himself) |
| Count first-time non-institutional 13D/13G rows logged at LOW; decide whether to widen stake alerts (`STAKES_NOTABLE_ONLY`) | 30 days of LOW rows | owner |

## 3. Optional improvements (suggested order)

1. **Alert-value analysis**: price move 1 day / 1 week / 1 month after each alert type, from `data/*.csv` and `data/halts.csv`. Needs a free price source. Medium effort. Depends on: a few months of data.
2. **Congress options detail**: strike and expiry from the filer's description line, shown on the card. Medium effort, parser change: replay real PTRs (see `tests/test_modules.py` fixtures) before shipping.
3. **Pin GitHub Actions to commit SHAs** (security finding S10, low). Small. Only if the owner agrees; his rule keeps v4/v5.
4. **Bump `actions/checkout` / `setup-python`** when GitHub stops forcing Node 24 on v4/v5, or if the owner lifts the version rule. Small; run Diagnostics after.
5. **Remove `box()` / `BOX_WIDTH`** once `fmtest` is no longer wanted (it is the only user). Small.

## 4. Awaiting the owner

| Item | Default today |
|---|---|
| Cluster floor | $250,000 (owner will change it himself) |
| Widen stake alerts | no |
| Finnhub key (market cap floor, earnings fallback) | not set |
| Pin actions to SHAs | no |
| Remove `kiianlow` as collaborator on `csp-scanner`; delete the fork `kiianlow/filings-monitor` | kept (useful for future work) |

## 5. Not possible / decided

Senate trades (blocked site), kick token expiry (owner: never expires), "OPTIONS KICK FAILED" restyle (inside the OPTIONS bot's protected block). See `DECISIONS.md`.
