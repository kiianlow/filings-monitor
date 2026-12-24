# Next steps

Nothing critical is open. Do not implement the optional items below unless the owner asks.

## 0. The 16 Dec 2026 upgrade (live since 16 Dec 2026)

| When | Do or check | Who |
|---|---|---|
| Go live | Done 16 Dec 2026: pull request #10 merged, `MY_TICKERS` added, Event Outcomes and Diagnostics green, `Kick.gs` and `Status.gs` pasted (New version), checkTriggers, testKick and testStatusJson correct | Kiian, done |
| Same release | Builds HQ: SCOUT CONGRESS reads OUTCOMES instead of HALTS, by the `stale` field | Claude, with the DROPS release |
| Day of the merge | Done 16 Dec 2026: Diagnostics, "Event outcomes connectivity", every source OK from GitHub (Forex Factory, BLS v1, Fed feed, Yahoo ES=F, earnings dates). Nasdaq and Wikipedia list refreshes are seen on the first monthly refresh | done |
| First `JOBLESS CLAIMS` or `US DATA` message (claims, 30 or 31 Dec 2026, 21:30 SGT) | it arrives once, about 25 minutes after. Later means Yahoo's calendar is slow: note by how much | Claude reads the run |
| Tue 5 to Thu 7 Jan 2027 | the first ISM and ADP results: names matched, no "no figure yet" | Claude reads the run |
| Next CPI, PPI, jobs or Fed release (first: jobs report, Fri 8 Jan 2027, 21:30 SGT) | the outcome message arrives about 25 minutes after, once | Kiian watches |
| Next earnings of a stock on `MY_TICKERS` (one reports 17 Dec after the US close) | one `EARNINGS · TICKER` message | Kiian watches |
| First month | insider and sale alerts about 30 a month (replay: 29 for 16 Nov-15 Dec). Tune `FOREIGN_NAMES` or `FORM144_MIN_VALUE` only if Kiian asks | Kiian |
| Any time | optional `BLS_API_KEY` | Kiian |
| Any time | delete `state/halts_seen.json` and `state/halts_state.json` on GitHub if wanted (no longer read; code commits never touch `state/`) | Kiian, optional |


## 1. Watch (no code)

| When | Check | If wrong |
|---|---|---|
| Next alerts after 18 Nov | Done: the card layout was settled with Kiian (2 Dec 2026). | |
| Mon 23 Nov, 07:00 SGT | Done: Kiian confirmed the Monday digests arrive (8 Dec 2026). | |
| Ongoing | heartbeat stays silent; no failed-workflow emails | Diagnostics, then `DEPLOYMENT.md` recovery table |

## 2. After about 30 days of data (settled 16 Dec 2026)

Settled by the 16 Dec 2026 upgrade: alerts now go only to names that matter, with the $250,000 cluster floor kept, and stake alerts stay notable filers only (Kiian). Kept below as history.

| Task | Depends on | Decision by |
|---|---|---|
| Review alert volume by type in `data/alerts.csv`; adjust `CLUSTER_MIN_TOTAL` if wanted | 30 days of alerts | owner (said he will adjust it himself) |
| Count first-time non-institutional 13D/13G rows logged at LOW; decide whether to widen stake alerts (`STAKES_NOTABLE_ONLY`) | 30 days of LOW rows | owner |

## 3. Ideas only, not planned

None is approved or open. Raise one only if Kiian asks (his rule of 16 Dec 2026: no outstanding items).

1. **Alert-value analysis**: price move 1 day / 1 week / 1 month after each alert type, from `data/*.csv` and `data/halts.csv`. Needs a free price source. Medium effort. Depends on: a few months of data.
2. **Congress options detail**: strike and expiry from the filer's description line, shown on the card. Medium effort, parser change: replay real PTRs (see `tests/test_modules.py` fixtures) before shipping.
3. Pin GitHub Actions to commit SHAs (security finding S10): done 23 Dec 2026 (D40).
4. **Bump `actions/checkout` / `setup-python`** (move the pinned commit) when GitHub stops forcing Node 24 on v4/v5, or if the owner lifts the version rule. Small; run Diagnostics after.
5. **Remove `box()` / `BOX_WIDTH`** once `fmtest` is no longer wanted (it is the only user). Small.

## 4. Owner decisions (all settled)

| Item | Default today |
|---|---|
| Cluster floor | $250,000 (owner will change it himself) |
| Widen stake alerts | no |
| Finnhub key (market cap floor, earnings fallback) | settled: key set (Kiian, 24 Dec 2026), reverses his 2 Dec 2026 choice |
| Pin actions to SHAs | settled: yes (Kiian, 2 Dec 2026), done 23 Dec 2026 with the repo move |
| Remove `kiianlow` as collaborator on `csp-scanner`; delete the fork `kiianlow/filings-monitor` | settled: the fork was deleted and both repos moved to kiianlow on 23 Dec 2026 |

## 5. Not possible / decided

Senate trades (blocked site), kick token expiry (owner: never expires). See `DECISIONS.md`.
