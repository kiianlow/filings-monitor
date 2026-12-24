# Decision log

Decisions that shape this project, so they are not re-argued or quietly reversed. Status: **Permanent** (changing it needs a new reason), **Review** (revisit when the stated condition is met), **Owner** (the owner's call; follow it).

---

### D1. Keep the architecture: GitHub Actions + repo as database + Apps Script clock
- **Problem:** the audit asked whether to retain, refactor, redesign or rebuild.
- **Alternatives:** a Python package refactor; a real database or object store; an always-on server.
- **Chosen because:** free, unattended, one user, deployed by pasting and merging. Every alternative adds cost or a moving part without fixing a measured problem.
- **Trade-offs:** about 290 state commits a day (history grows, 18.5 MB on 18 Nov); GitHub cron drift, covered by Kick.gs.
- **Status:** Permanent.

### D2. Free only; the repo stays public
- **Problem:** private repos get 2,000 Actions minutes a month; this uses far more.
- **Chosen because:** owner rule. **Trade-offs:** everything in the repo is public, so no secrets, chat id, emails or security reports here (D21).
- **Status:** Owner, permanent.

### D3. At-least-once delivery: retries plus a per-module outbox
- **Problem:** one failed send lost an alert.
- **Alternatives:** single attempt; a shared queue file.
- **Chosen because:** an undelivered message is saved to `state/outbox_<module>.json` (one writer each) and sent by the next run, marked "Delayed delivery". A Telegram read timeout is retried too: Telegram may have posted it, but a rare duplicate beats a lost alert.
- **Trade-offs:** possible duplicate after a slow Telegram reply. Outbox capped at 50, dropped after 48 h.
- **Status:** Permanent.

### D4. Mark an item seen only after it was handled
- **Problem:** SEC timeouts and PDF download failures marked items seen and lost them.
- **Chosen:** SEC filings go back on `state/queue.json` (3 tries); congress PDFs retry (6 tries); the congress alert cap and run budget leave the rest unseen.
- **Status:** Permanent.

### D5. Page through EDGAR's feed (up to 4 pages of 100)
- **Problem:** at the US close 60-70 filings arrive per 5 minutes; after a late run, older ones scrolled away. **Verified live** (Diagnostics `paging OK`).
- **Status:** Permanent.

### D6. Insider clusters need $250,000 of combined buying
- **Problem:** 188 cluster pings in 30 days, a quarter under $62K.
- **Chosen because:** replay of `data/buys.csv` gives 106 instead of 191. **Reverse:** `CLUSTER_MIN_TOTAL = 0`.
- **Status:** Owner (he will adjust it himself if he wants).

### D7. Halts: no `M`; market-wide codes; one key per level per day
- **Problem:** `M` was mislabelled and 65% of halt pings; real market-wide halts were not watched; a whole-market halt would overflow the 4,000-key seen list.
- **Chosen:** `ALERT_ON = T1, H10, MWC0-3, MWCQ`; market-wide rows keyed `MW|code|date`. **Reverse M:** add `"M"` to `ALERT_ON`.
- **Status:** Retired 16 Dec 2026: trading halts were removed (D34). Kept here for the history.

### D8. Heartbeat limits 12 h (SEC feeds), 48 h (congress); a red run when Telegram refuses the bot
- **Problem:** 96 h limits hid a dead monitor for four days; a revoked token was invisible.
- **Chosen because:** `health.json` is stamped around the clock (weekends included). A red heartbeat run triggers GitHub's failed-workflow email, the one channel that still works when Telegram does not.
- **Status:** Permanent.

### D9. Kick.gs starts congress (every 30 min) and the Monday digests (07:00 SGT)
- **Problem:** cron alone ran congress about 3 times a day and the digests up to 3.5 h late.
- **Chosen:** Apps Script kicks; crons stay as backup; the digests are send-once per week (`sent_week`), so two triggers cannot double-send.
- **Status:** Permanent.

### D10. Telegram token in Script Properties; no trigger-deleting functions
- **Problem:** token in source; `setup()`/`deleteTriggers()` could wipe every trigger.
- **Status:** Permanent.

### D11. Download only from official hosts
- **Problem:** a third-party page decided which Trump PDFs were downloaded and reported.
- **Chosen:** Trump PDFs only from `https://*.oge.gov`; SEC links only to `https://www.sec.gov/`.
- **Status:** Permanent.

### D12. Exact dependency pins; GitHub Actions stay at v4/v5
- **Problem:** `>=` pins installed a new release on every run with the token in the environment.
- **Trade-offs:** v4/v5 run on Node 20 forced to Node 24 with a warning; they work. Pinning actions to commit SHAs was considered and left optional.
- **Status:** Owner rule for the action versions; Review when GitHub drops Node 20 forcing.

### D13. 13D/13G stake alerts stay watchlist-only; no market cap floor
- **Problem:** widening stakes risks noise; the cap floor needs a (free) Finnhub key, which was not set (it is since 24 Dec 2026, D41).
- **Chosen:** keep as is; first-time non-institutional filings are logged at LOW so the volume can be measured. **Reverse:** `STAKES_NOTABLE_ONLY = False`; set `FINNHUB_KEY`.
- **Status:** Review after about 30 days of LOW rows.

### D14. Congress parser keeps every row, strips the repeated page heading, records the asset type
- **Problem:** a merge step dropped 263 of 3,768 real trades; the page heading's "$200?" broke 11 amounts; options showed as stock.
- **Chosen:** verified on 411 real filings: every old trade kept or corrected. `asset_type` added as the last CSV column (header rewritten once, rows untouched). `[GS]`/`[CS]` never alert as stocks.
- **Status:** Permanent.

### D15. Checkout the branch tip at job start; abort a failed rebase
- **Problem:** a queued run started from the commit current when it was queued and could repeat alerts (Monday digests are triggered twice at 23:00 UTC).
- **Status:** Permanent.

### D16. Run budgets: stop starting new work at 10 min (monitor, job limit 20) and 14 min (congress, limit 20)
- **Problem:** a job killed at its limit saves nothing, so its alerts repeat.
- **Status:** Permanent.

### D17. Halts: one gentle retry on Nasdaq's bot-check page, cookies kept
- **Problem:** about 1 in 80 runs gets a challenge page. Three quick tries escalated to a harder block.
- **Trade-offs:** a blocked run delays the halt about 5 minutes (next run, different machine). Nothing is lost.
- **Status:** Retired 16 Dec 2026 with the halts module (D34).

### D18. Events digest: a feed counts only if it holds the digest's week
- **Problem:** falling back to next week's feed on a Monday sent the following week as "this week" and recorded it as sent.
- **Chosen:** otherwise a failed fetch; backups retry. A forced Sunday-afternoon run accepts the coming week.
- **Status:** Permanent.

### D19. Messages are cards in the OPTIONS bot's shape
- **Problem:** owner wanted one tidy look across SCOUT.
- **Alternatives:** keep the old box (tidied in PR #6); full OPTIONS copy including a coloured status emoji in the title.
- **Chosen:** bold title with the priority as a tag, subtitle, plaintext block at 32 wide / 11-char labels, optional Do line, italic note, short tappable link. **No emoji in titles** (owner had the green/red circles removed earlier) and the block stays `language-plaintext` (stops Telegram colouring numbers).
- **Trade-offs:** long values wrap more at 32 wide; event names in the events digest may continue on a second line (owner asked for one entry per event: day, date, time, event).
- **Status:** Owner; Review if the owner reports wrapping on his phone (`CARD_WIDTH`).

### D20. Halts history in its own file `data/halts.csv`
- **Problem:** the planned alert-value analysis needs halts; `alerts.csv` belongs to monitor.yml (one writer per file).
- **Chosen:** halts.yml writes `data/halts.csv` (skip LUDP/LUDS, rolling year).
- **Status:** Retired 16 Dec 2026. The file stays in the repo as history with no writer (D34).

### D21. Audit reports stay out of the public repo
- **Problem:** one is a security report.
- **Chosen:** kept in the owner's local `audit/` folder. **Status:** Permanent.

### D22. How changes reach the repo
- **SUPERSEDED 23 Dec 2026 by D38:** the repo is kiianlow's own now and the fork is deleted. Until then:
- `gh` on the owner's Mac is **kiianlow** (read-only here). Branches go to the fork `kiianlow/filings-monitor` (Actions off), pull requests to `kiianwanted-byte/filings-monitor`; merges need the owner's account. Commits use the GitHub no-reply address. The owner has "Keep my email addresses private" on.
- **Status:** Permanent until the owner changes access.

### D23. Senate trades disabled
- **Problem:** the Senate site refuses GitHub's servers. **Status:** Permanent unless a free reachable source appears.

### D24. Kick token without expiry
- **Problem:** an expiring token adds a yearly chore that stops halts if missed. **Status:** Owner (decided 18 Nov 2026: keep non-expiring). Remade by kiianlow on 23 Dec 2026 with the repo move, because the old token belonged to kiianwanted-byte.

### D25. "OPTIONS KICK FAILED" warning left as it is
- **Problem:** it lives in the OPTIONS bot's block of the shared `Kick.gs`, which must stay byte-identical (parity test). **Status:** Done 23 Dec 2026: it says STOCKS KICK FAILED, changed together with STOCKS SCOUT (Kiian, 22 Dec 2026).

---

## The CONGRESS upgrade of 16 Dec 2026

Planned with Kiian on 16 Dec 2026 (vault note "Congress Scout Upgrade Plan"). "Kiian" marks his own choices: follow them. "Claude" marks details decided on his behalf: reversible, and listed in the CHANGELOG.

### D26. Fear & Greed sends only the shift (Kiian)
- **Problem:** the card carried the score, three past values, a note and a link. He only wants the change.
- **Chosen:** bold `FEAR & GREED`, a blank line, `Extreme Fear -> Fear`. Same trigger: a change of level.
- **Status:** Owner.

### D27. A blank line between days in the weekly events digest (Kiian)
- **Status:** Owner.

### D28. Event outcomes after the Fed, CPI, PPI and jobs releases (Kiian)
- **Problem:** the Monday digest says what is coming, not what came out.
- **Chosen:** one short message per release: actual against expected with a word, then the S&P 500 futures move in the 15 minutes after it. Bullish at +0.30% or more, Bearish at -0.30% or less, otherwise Little reaction. He agreed to label by the market's measured first reaction, not by a fixed rule of what the numbers mean. Expected from the Forex Factory feed events.py reads. Actual from the BLS API and the Fed's own press release feed. Futures from Yahoo (ES=F, 5-minute bars). The Fed message buzzes like every other (Kiian).
- **Trade-offs:** Yahoo's futures data runs about 10 minutes behind, so the message comes about 25 minutes after the release, not 15. The BLS API without a key allows 25 requests a day per address. The bot reads each release once, so this is enough. A free key (`BLS_API_KEY`) raises it to 500.
- **Changed 24 Dec 2026 (D43):** the message is a card, not a short message. The rest stands.
- **Status:** Owner. Review the ±0.30% threshold after a few months of messages.

### D29. How outcomes are worded and timed (Claude)
- Figures are month on month, seasonally adjusted, as Forex Factory lists them. Headline and core in one CPI and one PPI message. Payrolls and the jobless rate in one JOBS message.
- Core PPI is BLS "final demand less foods and energy" (WPSFD49104), the measure Forex Factory's "Core PPI m/m" describes. BLS also publishes "less foods, energy, and trade services" (WPSFD49116). The BLS website refuses scripts, so the match could not be checked against the release text.
- Inflation and the jobless rate compare at the 0.1 shown. Payrolls within 10K of the forecast read "As expected" (the monthly figure's sampling error is about ±100K).
- The Fed line: Hike, Cut or Hold with the new range. "Expected a hike" comes from the forecast against the previous rate (Forex Factory gives the top of the range). "As expected" when the actual top matches the forecast, else "Surprise".
- Each release is tried on every run until the official figure appears. After 3 hours without one, a single message says so. A release first seen over 24 hours late is dropped quietly. One reference month is sent once only. A message more than an hour late says when the release came out (Singapore time).
- **Changed 24 Dec 2026 (D43):** "As expected" now reads "In line", and the release time is always shown, not only on late messages.
- **Status:** Review.

### D30. yfinance only in the outcomes job (Claude)
- **Problem:** Yahoo answered plain requests with HTTP 429 on 16 Dec 2026. Only a browser imitation (curl_cffi, which yfinance uses) got through.
- **Chosen:** `yfinance==1.8.0` (the version STOCKS SCOUT runs, read from its run log) in `requirements-outcomes.txt`, installed only by outcomes.yml and Diagnostics, imported only when needed. The 5-minute filings monitor never loads it.
- **Status:** Permanent. Update the pin together with STOCKS SCOUT.

### D31. Names that matter (Kiian, list details Claude)
- **Problem:** about 14 SEC alerts a day across about 300 tickers, many in names nobody follows (PDD, CMP, a Gladstone fund). The Nasdaq-100 alone would lose famous S&P 500 names.
- **Chosen (Kiian):** insider buys, clusters and proposed sales reach Telegram only for the S&P 500, the Nasdaq-100, the biggest US-listed foreign names, his holdings and watchlist (`MY_TICKERS`, a secret), or a famous filer in any company. Proposed sales also need $100M (was $25M). Clusters keep their $250K floor. Stakes are unchanged (famous filers only).
- **Chosen (Claude):** S&P 500 from Wikipedia's list, Nasdaq-100 from Nasdaq's own list (Wikipedia's Nasdaq-100 article lost its member table in 2026). Refreshed monthly by monitor.yml into `state/index_members.json`, a list of implausible size refused, the last good list kept, retried after 6 hours, seed copies of 16 Dec 2026 in `names_seed.py`. The foreign list (`FOREIGN_NAMES`) is about 50 names of roughly $40B and up, over-the-counter names left out. A smaller foreign name that matters to Kiian goes in `MY_TICKERS`. Filtered alerts are still logged at LOW.
- **Replay, 16 Nov-15 Dec 2026:** 416 alerts sent become 45: 29 insider and sale alerts and 16 stakes.
- **Status:** Owner. Review the foreign list once a year.

### D32. A "Why:" line on insider buys, figures from Nasdaq (Kiian asked, source Claude)
- **Chosen:** one line, only when there is something to say: first or biggest insider buy here in N months (`data/buys.csv`), the stock 30% or more below its 52-week high. N is the history the file really holds, up to 6 months (it started on 28 Aug 2026), and nothing is said with under 2 months.
- **Why Nasdaq:** the plan said Yahoo's chart, but Yahoo refuses plain requests (D30). Nasdaq's quote summary answers them and is the host earnings.py already reads from GitHub. It gives the previous close and the 52-week high.
- **Status:** Review.

### D33. Congress: who, then size, stocks only (Kiian, fund reading Claude)
- **Chosen (Kiian):** members on `NOTABLE_MEMBERS` at any size. Everyone else only for a single trade whose band starts at $250,001. Funds and bonds dropped.
- **Chosen (Claude):** only the filer's own codes ST (stocks, including ADRs) and OP (options) count. ETFs (EF) count as funds. Older PDFs without a code count only if the name has no fund or ETF wording and the ticker is not shaped like a mutual fund's (five letters ending in X). The message lists only the qualifying lines and says how many were left out. A filing with none is not sent. Every trade is still logged.
- **Replay, 16 Nov-15 Dec 2026:** 6 filings sent become 2 (both famous members). The old rule also let a mutual fund through.
- **Status:** Owner.

### D34. Trading halts removed (Kiian)
- **Problem:** he found the halt alerts no help. The idea is kept in the vault.
- **Chosen:** halts.py, halts.yml, their tests and every reference removed. `data/halts.csv` stays as history. The two halts state files stay in `state/` (code commits never touch it) and are no longer read.
- **Kick (Claude):** the outcomes kick takes the halts kick's place in `Kick.gs`, so a refused outcomes kick counts towards FILINGS KICK FAILING and the KICK row, as the halts kick did.
- **Status:** Owner.

### D35. The outcomes job's health counts window time (Claude)
- **Problem:** the job runs only 06:00-20:00 New York on weekdays. Its last run is always hours old at night and over the weekend.
- **Chosen:** the heartbeat and the Status.gs OUTCOMES row call it stale once more than 3 hours of weekday 06:00-20:00 New York time have passed since its last good run. A normal night or weekend stays quiet, and a dead job stays red at any hour, including the 09:00 Singapore daily check. The job writes `last_ok` at least hourly while it runs.
- **Status:** Permanent.

### D36. `MY_TICKERS` never shows in the public repo (Kiian's rule, method Claude)
- **Problem:** the repo, its `state/` and `data/` files and its Actions logs are public. His holdings and watchlist must not be readable there.
- **Chosen:** the list is a GitHub secret. No code path logs a ticker from it, prints a message that names one, or writes one in the clear. An alert sent only because a stock is on the list leaves the same public trace as a name nobody follows: a LOW row in `alerts.csv`, no count in the run log, no send-attempt line, never the outbox. The cooldown of such a cluster is worked out from those public LOW rows (replayed so it runs 7 days from the alert, like a public one), so the filings monitor stores nothing about the list. The earnings cache (schedule and what was sent) is sealed in `outcomes_state.json`: HMAC-SHA256 keystream and tag, key from `MY_TICKERS` and the Telegram token, padded to 2 KB.
- **Trade-offs:** a private message that Telegram refuses is not kept for a later run. Changing `MY_TICKERS` or the Telegram token resets the sealed cache: a result already sent that day could come again. The sealed cache is re-sealed only when it changes, so a commit at an odd time can hint that a private result went out then. Re-sealing on every run hides that but grew the repo by about 125 MB a year (random bytes do not compress), so it is off. Kiian can ask for it, or for results sent only on a fixed 15-minute rhythm (about 35 MB a year, up to 15 minutes later). Run durations in the public Actions list remain a faint signal either way.
- **Status:** Permanent. The timing trade-off is Kiian's to revisit.

### D37. Earnings results for his holdings and watchlist (Kiian)
- **Chosen:** their own CONGRESS message: `EARNINGS · TICKER`, EPS against the estimate (Beat, Miss, In line to the cent), and the after-hours or pre-market move against the last regular close. Dates and EPS from Yahoo through yfinance, read once per New York day and checked every run on a report day.
- **Details (Claude):** a report with no time (Yahoo writes 00:00) belongs to the session in which its EPS first shows. A weekend report is sent on Monday with Monday's pre-market move. No EPS 18 hours after the report (weekends excepted): given up quietly, since Yahoo's future dates can be estimates.
- **Status:** Owner.

---

## The repo move of 23 Dec 2026

### D38. The repo lives under kiianlow (Kiian)
- **Problem:** two of his bots sat on a second GitHub account, so every change went through a fork and a second login.
- **Chosen:** GitHub's transfer, which keeps history, secrets and redirects. Branches are made in this repo. The repo stays public (a private one would need about five times the free Actions minutes).
- **Status:** Owner. Never create a repo or fork at the old address: it ends the redirects.

### D39. Trump and the heartbeat start from the clock (Kiian asked, method Claude)
- **Problem:** both ran from GitHub's cron only, and that cron drifts by hours.
- **Chosen:** `Kick.gs` starts `trump.yml` once per Singapore day from 10:00 and `heartbeat.yml` once per 6-hour slot (00, 06, 12, 18 UTC). The crons stay as the backup. Trump remembers what it sent, so a second run is harmless. The heartbeat keeps no memory, so its cron run first asks GitHub whether a clock run went green in the last 6 h 5 min and then stands down. If GitHub cannot say, it runs.
- **Trade-off:** if the clock dies right after a run, the first cron heartbeat stands down and the next one, 6 hours later, runs.
- **Status:** Permanent.

### D40. GitHub Actions pinned to commits (Kiian, 2 Dec 2026)
- **Chosen:** the commits the v4 and v5 tags pointed to on 23 Dec 2026 (checkout v4.4.0, setup-python v5.6.0), so nothing about the runs changed. A test refuses a bare tag.
- **Trade-off:** fixes no longer arrive by themselves. Move the pin on purpose, and run Diagnostics after.
- **Status:** Owner.

### D41. The Finnhub key is set (Kiian, 24 Dec 2026)
- **Problem:** Nasdaq's calendar times out from GitHub's machines since 20 Dec 2026, so the digest for the week of 21 Dec never went out. The fallback had no key.
- **Chosen:** a free Finnhub key in the secret `FINNHUB_KEY`. Reverses his 2 Dec 2026 choice of no key.
- **Trade-off:** the same key turns on `MIN_MARKET_CAP`. Insider buys in companies under $300M no longer alert, famous filers and `MY_TICKERS` included, and leave no row in `alerts.csv`.
- **Status:** Owner. **Reverse:** delete the secret.

### D42. Results for every big US figure on the Monday list (Kiian, 24 Dec 2026)
- **Problem:** the Monday list named Core PCE, GDP, durable goods and claims for 23 Dec 2026, and no result came. D28 covered the Fed, CPI, PPI and jobs only. Kiian: "ensure that i will recieve the events results. such as those consumer inflation results etc."
- **Chosen:** a result for each figure the Monday list shows and that has a forecast. Everything released at the same minute goes in one message (`US DATA`, or the figure's own name when it is alone). Core PCE and GDP come from the BEA's own feed and release page. Job openings come from the BLS. The rest come from Yahoo's economic calendar, which is also the backup when the BLS or the BEA has no answer. CPI gains the yearly rate, the jobs report gains wages, both when Forex Factory lists them.
- **Not covered, on purpose:** speeches, minutes and the Beige Book (no figure), the weekly ADP estimate (no forecast), the GDP price index (Yahoo's series is a different one), the S&P Global PMIs (no free source found). Diagnostics lists any figure on the Monday list that has no result.
- **Rejected:** FRED (timed out from GitHub), the Labor Department's claims page (refuses scripts), `yfinance`'s own calendar call (it reads a real 0.0% as no figure).
- **Trade-offs:** weekly jobless claims mean one more short message on most Thursdays. When a figure is missing an hour after the release, the message goes out and says so. When CPI, PPI, the jobs report or the Fed share the minute, only their message tells the market's move.
- **Status:** Owner. **Reverse:** take the row out of `DATA` in `outcomes.py`.

### D43. Event and earnings results are cards; only Fear & Greed is short (Kiian asked, layout Claude, 24 Dec 2026)
- **Problem:** Claude had given these results the short style Kiian worded for Fear & Greed. With one figure it held. The first message with five figures wrapped into a wall of text. Kiian: "This is not the right message style for Congress, completely off."
- **Chosen:** the fleet card for both. One figure per line (actual, expected, one word), the market's reaction as the tag beside the title, the release time under it. Labels of 10 letters or fewer, so the columns line up in the 32-wide block.
- **Rejected:** long labels on two lines (back to the wrapping), and a card for Fear & Greed (its text is Kiian's own).
- **Trade-off:** some labels are short forms: Ex-transp. is durable goods without transport, Ex-autos is retail sales without cars, Jobless is the unemployment rate.
- **Status:** Owner.
