#!/usr/bin/env python3
"""
outcomes.py - what came out of the big US releases, and earnings results

Added 16 Dec 2026 at Kiian's request. Two kinds of message, both cards in
the same shape as every other CONGRESS alert (monitor.card). Until 24 Dec
2026 they were plain lines like the Fear & Greed message, which wrapped into
a wall of text once a release had several figures (Kiian: "not the right
message style for Congress").

  After a Fed rate decision, CPI, PPI or the jobs report, about 25 minutes
  after the release (Yahoo's futures data runs about 10 minutes behind):

      CPI · BEARISH
      Consumer prices · 21:30 SGT 10 Dec
                 Actual  Exp.
      Headline     0.4%  0.3% Hotter
      Core         0.3%  0.3% In line

      S&P fut    -0.45% in 15 min

  After the other big US figures on the Monday list (Core PCE, GDP, retail
  sales, ISM, ADP, jobless claims, durable goods, consumer sentiment), one
  message per release time (added 24 Dec 2026, Kiian: "ensure that i will
  receive the events results"):

      US DATA · LITTLE REACTION
      Released 21:30 SGT 23 Dec
                 Actual  Exp.
      Core PCE     0.2%  0.2% In line
      GDP          4.3%  4.3% In line
      Claims       181K  190K Stronger

      S&P fut    +0.05% in 15 min

  After a company on the private MY_TICKERS list reports:

      EARNINGS · ACME · BEAT
      Quarterly result
      EPS         $0.95
      Expected    $0.85
      After hours +4.2%

Where the numbers come from:
  release times, expected   Forex Factory weekly feed (the one events.py
                            reads); it has forecast and previous, no actual
  CPI, PPI, jobs actual     BLS public API (v1 without a key, v2 with the
                            optional BLS_API_KEY secret)
  Core PCE, GDP actual      the BEA's own release feed and release page
  the other US figures      Yahoo's economic calendar, through yfinance; also
                            the backup when the BLS or the BEA has no answer
  Fed decision              the Fed's monetary policy press release feed
                            and the FOMC statement it links to
  the market's reaction     S&P 500 futures (ES=F) 5-minute bars from
                            Yahoo's chart endpoint, through yfinance
  earnings dates and EPS    Yahoo, through yfinance

Bullish and Bearish are the market's measured first reaction, not a rule
about what the numbers should mean (Kiian agreed, 16 Dec 2026).

Kicked by Kick.gs every 5 minutes, 06:00-20:00 New York time on weekdays,
with a GitHub cron as the backup. A run with nothing due reads its state
file and stops, without touching the network.

Privacy: the repo, its state/ files and its Actions logs are public. The
tickers in MY_TICKERS are never logged, and the earnings schedule this
module keeps is stored sealed (encrypted with a key derived from the
secret). Earnings messages never go to the outbox file, which is committed.

Run modes:
    python outcomes.py          normal run
    python outcomes.py test     connectivity check, sends nothing
"""

import contextlib
import io
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import requests

from events import THIS_WEEK, fetch_week, wanted
from monitor import (DOT, STATE_DIR, card, flush_outbox, load_json, log,
                     parse_symbols, save_json, seal, secret_key,
                     telegram, unseal)

STATE_FILE = STATE_DIR / "outcomes_state.json"

# Kiian's holdings and watchlist (GitHub secret, comma separated), as he
# wrote them: 'BF.B' stays 'BF.B' in a message. Empty: no earnings work.
MY_TICKERS = parse_symbols(os.environ.get("MY_TICKERS", ""))

UTC = timezone.utc
NY = ZoneInfo("America/New_York")
SGT = timezone(timedelta(hours=8))

# ---------------------------------------------------------------
# Dials
# ---------------------------------------------------------------

OUTCOME_DELAY_MIN = 15        # look for the result this long after the release
MARKET_WINDOW_MIN = 15        # the futures move is measured over this window
MARKET_WAIT_MIN = 60          # wait this long for Yahoo's futures bars, then
                              # send without the move
OUTCOME_GIVE_UP_MIN = 180     # no official figure by then: say so, stop trying
OUTCOME_MAX_AGE_H = 24        # older than this when first seen: no longer news

# The reaction label, on the move as shown (two decimals), so the word and
# the number never disagree. 0.3% in 15 minutes is a clear move for S&P 500
# futures; most releases move them less (Kiian's plan, 16 Dec 2026).
BULLISH_PCT = 0.3
BEARISH_PCT = -0.3

# Payrolls this close to the forecast, in thousands, read "In line".
# The monthly figure's own sampling error is about +/-100K, so a 10K miss
# is noise. Inflation and the unemployment rate compare at the 0.1 shown.
PAYROLLS_IN_LINE_K = 10
CLAIMS_IN_LINE_K = 5          # the same for weekly jobless claims, which move
                              # by a few thousand every week
OPENINGS_IN_LINE_K = 50       # and for monthly job openings, out of millions
DATA_WAIT_MIN = 60            # several figures at one time: wait this long for
                              # all of them, then send the ones that are out

CALENDAR_REFRESH_H = 6        # read the Forex Factory feed again after this
CALENDAR_RETRY_MIN = 30       # after a failed read, not every 5-minute run
                              # (it answers 429 to quick repeats)
CALENDAR_MAX_AGE_H = 12       # an older copy means the feed is failing: the
                              # health stamp stops so the heartbeat reports it
STAMP_EVERY_MIN = 60          # refresh last_ok at most this often when nothing
                              # else changed, so a quiet run commits nothing
SEEN_MAX = 200                # sent and given-up release keys kept

# Earnings results
EARNINGS_LOOKBACK_H = 72      # reports kept from the daily read: this far back
                              # (a Friday evening or Saturday report is first
                              # seen on Monday morning)
EARNINGS_AHEAD_H = 36         # ... and this far ahead
EARNINGS_GIVE_UP_H = 18       # no reported EPS by then (weekends not counted,
                              # see earnings_deadline): stop, quietly (dates
                              # from Yahoo can be estimates that moved)
EARNINGS_MOVE_WAIT_MIN = 90   # no trade after the report by then: send anyway
EARNINGS_RETRY_MIN = 30       # a failed daily read is tried again after this
EARNINGS_MIN_ANSWERED = 0.5   # share of tickers that must answer the daily read
EPS_IN_LINE = 0.005           # same figure to the cent reads "In line"
EARNINGS_KEEP_DAYS = 5        # sent keys kept this long (past every deadline)
EARNINGS_SESSION_OPEN = (9, 30)
EARNINGS_SESSION_CLOSE = (16, 0)
EARNINGS_WEEKEND_DEADLINE = (12, 0)   # a weekend report waits until Monday noon
# Stop starting lookups (releases and earnings) after this many seconds. The run
# step is stopped at 8 minutes (outcomes.yml); what is left is done on the
# next run. Review, 16 Dec 2026.
EARNINGS_BUDGET_S = 4 * 60

BLS_V1 = "https://api.bls.gov/publicAPI/v1/timeseries/data/"
BLS_V2 = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
BLS_API_KEY = os.environ.get("BLS_API_KEY", "")
FED_FEED = "https://www.federalreserve.gov/feeds/press_monetary.xml"
FED_HOST = "https://www.federalreserve.gov/"
BEA_FEED = "https://apps.bea.gov/rss/rss.xml"
BEA_HOST = "https://www.bea.gov/"
YAHOO_CALENDAR = "https://query1.finance.yahoo.com/v1/finance/visualization"
FUTURES = "ES=F"

# Forex Factory titles (lower case) -> (release, part). Headline and core in
# one CPI and one PPI message, payrolls and the jobless rate in one JOBS one.
TRACKED = {
    "cpi m/m": ("CPI", "headline"),
    "core cpi m/m": ("CPI", "core"),
    "cpi y/y": ("CPI", "yearly"),
    "ppi m/m": ("PPI", "headline"),
    "core ppi m/m": ("PPI", "core"),
    "non-farm employment change": ("JOBS", "payrolls"),
    "nonfarm payrolls": ("JOBS", "payrolls"),
    "non-farm payrolls": ("JOBS", "payrolls"),
    "unemployment rate": ("JOBS", "unemployment"),
    "average hourly earnings m/m": ("JOBS", "wages"),
    "federal funds rate": ("FED", "rate"),
}
# The other US figures (24 Dec 2026). One kind, DATA: everything released at
# the same minute goes in one message. Only a figure on the Monday list
# (events.wanted) is tracked. Not here, on purpose: speeches, minutes and the
# Beige Book (no figure), the weekly ADP estimate (never a forecast), the GDP
# price index (Yahoo's figure is a different series from Forex Factory's) and
# the S&P Global PMIs (no free source found, 24 Dec 2026).
#   part: (Forex Factory titles, message title when it is alone, label,
#          Yahoo calendar name or None, how it is written, how it is worded)
DATA = {
    "pce": (("core pce price index m/m",), "PCE INFLATION", "Core PCE",
            r"Core PCE Price Index MM", "pct", "price"),
    "gdp": (("advance gdp q/q", "prelim gdp q/q", "final gdp q/q"), "GDP", "GDP",
            r"GDP (Advance|2nd Estimate|Prelim|Final)", "pct", "growth"),
    "retail": (("retail sales m/m",), "RETAIL SALES", "Retail",
               r"Retail Sales MM", "pct", "growth"),
    "retail_core": (("core retail sales m/m",), "RETAIL SALES",
                    "Ex-autos",
                    r"Retail Sales Ex-Autos MM", "pct", "growth"),
    "ism_factory": (("ism manufacturing pmi",), "ISM MANUFACTURING",
                    "ISM mfg", r"ISM Manufacturing PMI", "index", "growth"),
    "ism_prices": (("ism manufacturing prices",), "ISM MANUFACTURING",
                   "ISM prices", r"ISM Mfg Prices Paid", "index", "price"),
    "ism_services": (("ism services pmi",), "ISM SERVICES", "ISM serv.",
                     r"ISM N-Mfg PMI", "index", "growth"),
    "adp": (("adp non-farm employment change",), "ADP JOBS", "ADP jobs",
            r"ADP National Employment", "jobs", "growth"),
    "claims": (("unemployment claims",), "JOBLESS CLAIMS", "Claims",
               r"Initial Jobless Clm", "claims", "claims"),
    "openings": (("jolts job openings",), "JOB OPENINGS", "Openings",
                 None, "openings", "growth"),       # not in Yahoo's calendar
    "wage_costs": (("employment cost index q/q",), "WAGE COSTS", "Wage costs",
                   r"Employment Costs", "pct", "price"),
    "durable": (("durable goods orders m/m",), "DURABLE GOODS", "Durables",
                r"Durable Goods", "pct", "growth"),
    "durable_core": (("core durable goods orders m/m",), "DURABLE GOODS",
                     "Ex-transp.",
                     r"Durables Ex-Transport", "pct", "growth"),
    "sentiment": (("prelim uom consumer sentiment", "revised uom consumer sentiment"),
                  "CONSUMER SENTIMENT", "Sentiment",
                  r"U Mich Sentiment (Prelim|Final)", "index", "growth"),
    "confidence": (("cb consumer confidence",), "CONSUMER CONFIDENCE",
                   "Confidence", r"Consumer Confidence", "index", "growth"),
}
TRACKED.update({title: ("DATA", part) for part, row in DATA.items() for title in row[0]})

TITLES = {"CPI": "CPI", "PPI": "PPI", "JOBS": "JOBS", "FED": "FED RATE",
          "DATA": "US DATA"}
# The plain words under the title. The other figures are named in the block.
SUBTITLES = {"CPI": "Consumer prices", "PPI": "Producer prices",
             "JOBS": "Monthly jobs report", "FED": "Fed decision"}
PART_ORDER = {"CPI": ("headline", "core", "yearly"), "PPI": ("headline", "core"),
              "JOBS": ("payrolls", "unemployment", "wages"), "FED": ("rate",),
              "DATA": tuple(DATA)}
WHERE = {"CPI": "bls.gov", "PPI": "bls.gov", "JOBS": "bls.gov",
         "FED": "federalreserve.gov", "DATA": "forexfactory.com/calendar"}
# Shown only when the calendar lists them (added 24 Dec 2026).
ONLY_IF_LISTED = {"yearly", "wages"}

# BLS series, all seasonally adjusted, month on month as Forex Factory
# lists them. Core PPI is final demand less foods and energy, the measure
# Forex Factory's "Core PPI m/m" describes (checked 16 Dec 2026; BLS also
# publishes "less foods, energy, and trade services", WPSFD49116).
BLS_SERIES = {
    "CPI": {"headline": "CUSR0000SA0", "core": "CUSR0000SA0L1E",
            "yearly": "CUUR0000SA0"},       # the yearly rate is not adjusted
    "PPI": {"headline": "WPSFD4", "core": "WPSFD49104"},
    "JOBS": {"payrolls": "CES0000000001", "unemployment": "LNS14000000",
             "wages": "CES0500000003"},
}
OPENINGS_SERIES = "JTS000000000000000JOL"     # thousands, adjusted
# The same figures in Yahoo's calendar, the backup when the BLS has no answer
# (without a key it takes 25 requests a day per address, and GitHub's machines
# share theirs with others).
YAHOO_BACKUP = {
    "CPI": {"headline": r"CPI MM, SA", "core": r"Core CPI MM, SA",
            "yearly": r"CPI YY, NSA"},
    "PPI": {"headline": r"PPI Final Demand MM", "core": r"PPI exFood/Energy MM"},
    "JOBS": {"payrolls": r"Non-Farm Payrolls", "unemployment": r"Unemployment Rate",
             "wages": r"Average Earnings MM"},
}

session = requests.Session()


# ---------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------

def iso(d):
    return d.astimezone(UTC).isoformat(timespec="seconds")


def parse_time(text):
    try:
        d = datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=UTC)


def ff_number(text):
    """'0.3%' -> 0.3, '-10K' -> -10.0, '1.2M' -> 1200.0 (thousands), '' -> None."""
    s = str(text or "").strip().replace(",", "").replace("%", "")
    mult = 1.0
    if s[-1:].upper() == "K":
        s = s[:-1]
    elif s[-1:].upper() == "M":
        s, mult = s[:-1], 1000.0
    try:
        return float(s) * mult
    except ValueError:
        return None


def tidy(x, places):
    """Round for display; adding 0.0 turns -0.0 into 0.0."""
    return round(x, places) + 0.0


def keep_list(items, cap=SEEN_MAX):
    return list(dict.fromkeys(items))[-cap:]


# ---------------------------------------------------------------
# The calendar (Forex Factory)
# ---------------------------------------------------------------

def fetch_calendar():
    """This week's Forex Factory feed (a list), or None."""
    return fetch_week(THIS_WEEK)


def releases_from_feed(data):
    """{key: {kind, when, parts: {part: {forecast, previous}}}} for the
    tracked US releases in a feed. key is 'CPI|2026-12-10T13:30Z'."""
    out = {}
    for ev in data or []:
        if (ev.get("country") or "").upper() != "USD":
            continue
        title = re.sub(r"\s+", " ", str(ev.get("title") or "")).strip().lower()
        if title not in TRACKED:
            continue
        when = parse_time(str(ev.get("date") or "").replace("Z", "+00:00"))
        if when is None:
            continue
        kind, part = TRACKED[title]
        if kind == "DATA" and not wanted(ev):
            continue                         # not on the Monday list either
        ny = when.astimezone(NY)
        if (ny.hour, ny.minute) == (0, 0):
            continue                         # tentative: the feed has no time yet
        when = when.astimezone(UTC)
        key = f"{kind}|{when:%Y-%m-%dT%H:%MZ}"
        rel = out.setdefault(key, {"kind": kind, "when": iso(when), "parts": {}})
        rel["parts"][part] = {"forecast": str(ev.get("forecast") or ""),
                              "previous": str(ev.get("previous") or "")}
    return out


def refresh_calendar(state, now):
    """Read the feed again when the cached copy is CALENDAR_REFRESH_H old.
    A failed read keeps the old copy. Releases still waiting from the old
    copy are kept too (the feed rolls to a new week on Sunday). Returns an
    error text when the copy in hand is too old to trust, else None."""
    cal = state.setdefault("calendar", {})
    fetched = parse_time(cal.get("fetched"))
    tried = parse_time(cal.get("tried"))
    if (fetched is None or now - fetched >= timedelta(hours=CALENDAR_REFRESH_H)) and (
            tried is None or now - tried >= timedelta(minutes=CALENDAR_RETRY_MIN)):
        cal["tried"] = iso(now)
        data = fetch_calendar()
        # An empty list is treated as a failed read: a real week always
        # lists something, and an empty read used to drop every future
        # release until the next read (review 2, 16 Dec 2026).
        if data:
            fresh = releases_from_feed(data)
            # Only a release whose time has passed is kept when the feed no
            # longer lists it (the Sunday roll to a new week). One the feed
            # moved to another date is dropped: kept, it sent a second CPI
            # message on the old date (review, 16 Dec 2026).
            for key, rel in (cal.get("releases") or {}).items():
                when = parse_time(rel.get("when"))
                if key not in fresh and when and timedelta(0) <= now - when \
                        < timedelta(hours=OUTCOME_MAX_AGE_H):
                    fresh[key] = rel
            cal["releases"] = fresh
            cal["fetched"] = iso(now)
            fetched = now
            log(f"outcomes: calendar read, {len(fresh)} tracked release(s)")
        else:
            log("outcomes: calendar feed unreadable, keeping the last copy")
    if fetched is None or now - fetched > timedelta(hours=CALENDAR_MAX_AGE_H):
        return "calendar feed unreadable for over " f"{CALENDAR_MAX_AGE_H}h"
    return None


# ---------------------------------------------------------------
# Actual figures: BLS and the Fed
# ---------------------------------------------------------------

def bls_fetch(series, start_year, end_year):
    """{series: {(year, month): value}} from the BLS API, or None when it
    did not answer or refused (for example the keyless daily limit of 25).
    The key, when set, goes in the JSON body, never in a URL or a log."""
    body = {"seriesid": list(series), "startyear": str(start_year),
            "endyear": str(end_year)}
    url = BLS_V1
    if BLS_API_KEY:
        body["registrationkey"] = BLS_API_KEY
        url = BLS_V2
    try:
        r = session.post(url, json=body, timeout=30,
                         headers={"Content-Type": "application/json"})
        if r.status_code != 200:
            log(f"outcomes: BLS HTTP {r.status_code}")
            return None
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        log(f"outcomes: BLS unreachable ({type(e).__name__})")
        return None
    if data.get("status") != "REQUEST_SUCCEEDED":
        log(f"outcomes: BLS refused: {str(data.get('message'))[:120]}")
        return None
    out = {}
    for s in (data.get("Results") or {}).get("series") or []:
        vals = {}
        for row in s.get("data") or []:
            m = re.fullmatch(r"M(\d\d)", str(row.get("period") or ""))
            if not m or m.group(1) == "13":          # M13 is the annual average
                continue
            try:
                vals[(int(row["year"]), int(m.group(1)))] = float(row["value"])
            except (KeyError, TypeError, ValueError):
                continue                             # "-" for a missing month
        out[str(s.get("seriesID"))] = vals
    return out


def month_before(y, m):
    return (y - 1, 12) if m == 1 else (y, m - 1)


def month_key(rel):
    """'CPI|2026-11' for a CPI, PPI or jobs release (its reference month),
    None for the Fed. One reference month is only ever sent once."""
    if rel.get("kind") not in BLS_SERIES:
        return None
    when = parse_time(rel.get("when")).astimezone(NY)
    y, m = month_before(when.year, when.month)
    return f"{rel['kind']}|{y}-{m:02d}"


def bls_actuals(kind, when):
    """{part: value} for a CPI, PPI or jobs release, or None while the
    reference month (the month before the release) is not published."""
    rel = when.astimezone(NY)
    ref = month_before(rel.year, rel.month)
    prev = month_before(*ref)
    series = BLS_SERIES[kind]
    # The yearly rate needs the same month a year earlier.
    start = ref[0] - 1 if "yearly" in series else prev[0]
    data = bls_fetch(list(series.values()), start, ref[0])
    if not data:
        return None
    out = {}
    for part, sid in series.items():
        vals = data.get(sid) or {}
        if ref not in vals:
            continue
        if part == "unemployment":
            out[part] = tidy(vals[ref], 1)
        elif part == "yearly":
            ago = vals.get((ref[0] - 1, ref[1]))
            if ago:
                out[part] = tidy((vals[ref] / ago - 1) * 100, 1)
        elif prev not in vals:
            continue
        elif part == "payrolls":
            out[part] = int(round(vals[ref] - vals[prev]))      # thousands
        else:
            out[part] = tidy((vals[ref] / vals[prev] - 1) * 100, 1)
    return out or None


def openings_actual(when):
    """Job openings in thousands (JOLTS), or None while the reference month is
    not published. It comes out early in the second month after, or in the
    last days of the month after (29 Apr 2025 had March). The older month is
    always there, so the wrong guess would send an old figure."""
    rel = when.astimezone(NY)
    ref = month_before(rel.year, rel.month)
    if rel.day < 20:
        ref = month_before(*ref)
    data = bls_fetch([OPENINGS_SERIES], ref[0], ref[0])
    return ((data or {}).get(OPENINGS_SERIES) or {}).get(ref)


FED_RE = re.compile(
    r"Committee decided to (raise|increase|lower|reduce|maintain) the target "
    r"range for the federal funds rate(?: by (\d+(?:-\d+/\d+)?|\d+/\d+) "
    r"percentage points?)? (?:to|at) (\d+(?:-\d+/\d+)?|\d+/\d+) to "
    r"(\d+(?:-\d+/\d+)?|\d+/\d+) percent", re.IGNORECASE)


def fraction(text):
    """'4-1/4' -> 4.25, '3/4' -> 0.75, '4' -> 4.0, as the Fed writes rates."""
    s = str(text).strip()
    whole, frac = "0", ""
    if "-" in s:
        whole, frac = s.split("-", 1)
    elif "/" in s:
        frac = s
    else:
        whole = s
    val = float(whole)
    if frac:
        num, den = frac.split("/")
        val += float(num) / float(den)
    return val


def parse_fed_statement(page):
    """{action, change, low, high} from an FOMC statement, or None. Reads
    only the 'Committee decided to ...' sentence, so a dissent that names
    another move is never taken for the decision."""
    text = re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", str(page or ""))))
    m = FED_RE.search(text)
    if not m:
        return None
    verb = m.group(1).lower()
    action = {"raise": "Hike", "increase": "Hike", "lower": "Cut",
              "reduce": "Cut", "maintain": "Hold"}[verb]
    change = 0.0 if action == "Hold" else (fraction(m.group(2)) if m.group(2) else None)
    return {"action": action, "change": change,
            "low": fraction(m.group(3)), "high": fraction(m.group(4))}


def statement_links(feed, when):
    """Links to 'FOMC statement' releases published within 12 hours of
    `when`, from the Fed's own site only."""
    out = []
    for item in re.findall(r"<item>(.*?)</item>", str(feed or ""), re.S):
        title = re.search(r"<title>(.*?)</title>", item, re.S)
        link = re.search(r"<link>(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?</link>", item, re.S)
        pub = re.search(r"<pubDate>(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?</pubDate>", item, re.S)
        if not (title and link and pub) or "fomc statement" not in title.group(1).lower():
            continue
        url = link.group(1).strip()
        if not url.startswith(FED_HOST):
            continue
        try:
            at = parsedate_to_datetime(pub.group(1).strip())
        except (TypeError, ValueError):
            continue
        if at.tzinfo is None:                    # "-0000": read as UTC
            at = at.replace(tzinfo=UTC)
        if abs(at - when) <= timedelta(hours=12):
            out.append(url)
    return out


def _get_text(url):
    try:
        r = session.get(url, timeout=30, headers={"User-Agent": BROWSER_UA})
    except requests.RequestException as e:
        log(f"outcomes: {urlsplit(url).hostname} unreachable ({type(e).__name__})")
        return None
    if r.status_code != 200:
        log(f"outcomes: {urlsplit(url).hostname} HTTP {r.status_code}")
        return None
    # The Fed's pages are UTF-8 but name no charset, so requests reads
    # them as Latin-1. The 9 Dec 2026 statement has a narrow no-break space
    # after "1/4", which then broke the decision sentence. Found in the
    # 16 Dec 2026 dry run.
    return r.content.decode("utf-8", errors="replace")


BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")


def fed_statement(when):
    """The decision in the FOMC statement released around `when`, or None
    while it is not out (or could not be read)."""
    feed = _get_text(FED_FEED)
    for url in statement_links(feed, when) if feed else []:
        found = parse_fed_statement(_get_text(url))
        if found:
            return found
    return None


# ---------------------------------------------------------------
# Actual figures: the BEA (Core PCE and GDP)
# ---------------------------------------------------------------

BEA_TITLES = {"pce": r"Personal Income and Outlays\b",
              "gdp": r"(GDP|Gross Domestic Product)\b.*\bEstimate"}


def plain_text(page):
    """A page's words without its tags, in one line."""
    text = re.sub(r"(?s)<(script|style)\b.*?</\1>", " ", str(page or ""))
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", text)))


def bea_items(feed, when):
    """{"pce": item, "gdp": item} of the BEA feed: the national releases
    published within 12 hours of `when`. County and state releases have no
    'Estimate' in the title."""
    out = {}
    for item in re.findall(r"(?s)<item\b[^>]*>(.*?)</item>", str(feed or "")):
        title = re.search(r"(?s)<title>(.*?)</title>", item)
        pub = re.search(r"(?s)<pubDate>(.*?)</pubDate>", item)
        if not (title and pub):
            continue
        try:
            at = parsedate_to_datetime(pub.group(1).strip())
        except (TypeError, ValueError):
            continue
        if at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        if abs(at - when) > timedelta(hours=12):
            continue
        for part, pattern in BEA_TITLES.items():
            if re.match(pattern, unescape(title.group(1)).strip()):
                out.setdefault(part, item)
    return out


def parse_core_pce(page):
    """The month's change in the PCE price index without food and energy,
    from the release page's table (the last column is the new month)."""
    text = plain_text(page).replace("\u2212", "-").replace("\u2013", "-")
    m = re.search(r"PCE price index,? excluding food and energy((?: -?\d+\.\d)+)(?!\d)",
                  text, re.IGNORECASE)
    return tidy(float(m.group(1).split()[-1]), 1) if m else None


def bea_actuals(parts, when):
    """{part: value} for Core PCE and GDP, whichever is wanted and out."""
    want = [p for p in BEA_TITLES if p in parts]
    items = bea_items(_get_text(BEA_FEED), when) if want else {}
    out = {}
    if "gdp" in want and "gdp" in items:
        m = re.search(r"(?s)<main>\s*<current>.*?<percentChange>\s*([+-]?\d+(?:\.\d+)?)\s*"
                      r"</percentChange>.*?</current>", items["gdp"])
        if m:
            out["gdp"] = tidy(float(m.group(1)), 1)
    if "pce" in want and "pce" in items:
        link = re.search(r"(?s)<link>(.*?)</link>", items["pce"])
        url = link.group(1).strip() if link else ""
        value = parse_core_pce(_get_text(url)) if url.startswith(BEA_HOST) else None
        if value is not None:
            out["pce"] = value
    return out


# ---------------------------------------------------------------
# Yahoo, through yfinance (imported only when needed)
# ---------------------------------------------------------------

_yf = None


def _yfinance():
    global _yf
    if _yf is None:
        import yfinance                                   # noqa: WPS433
        logging.getLogger("yfinance").setLevel(logging.CRITICAL)
        _yf = yfinance
    return _yf


@contextlib.contextmanager
def _quiet():
    """yfinance prints problems with the ticker in them ('ACME: possibly
    delisted'). The Actions log is public and tickers can be private, so
    anything it prints is swallowed."""
    with contextlib.redirect_stdout(io.StringIO()), \
            contextlib.redirect_stderr(io.StringIO()):
        yield


def yahoo_symbol(symbol):
    """Yahoo writes share classes with a dash: BF.B and BF/B are BF-B."""
    return re.sub(r"[./]", "-", str(symbol).upper())


def yahoo_bars(symbol, start, end):
    """[(bar start UTC, close)] of 5-minute bars, pre and post market
    included, or [] if Yahoo had none or could not be read."""
    try:
        yf = _yfinance()
        with _quiet():
            df = yf.Ticker(symbol).history(
                start=start, end=end + timedelta(minutes=5), interval="5m",
                prepost=True, auto_adjust=False, actions=False)
        out = []
        for ts, close in df["Close"].items():
            if close == close:                            # not NaN
                out.append((ts.to_pydatetime().astimezone(UTC), float(close)))
        return out
    except Exception as e:                                # noqa: BLE001
        log(f"outcomes: Yahoo bars unavailable ({type(e).__name__})")
        return []


def yahoo_calendar(when):
    """[(name, time UTC, actual or None)]: the US rows of Yahoo's economic
    calendar on the day of `when`. [] when Yahoo could not be read. yfinance's
    own calendar call is not used: it turns an actual of 0 into 'no figure'
    (retail sales came out at 0.0% on 16 Dec 2026), and it cannot ask for one
    country, so a busy day takes several pages that can skip a row."""
    day = when.astimezone(UTC)
    body = {"sortType": "DESC", "entityIdType": "economic_event",
            "sortField": "startdatetime", "size": 100, "offset": 0,
            "includeFields": ["econ_release", "country_code", "startdatetime",
                              "after_release_actual"],
            "query": {"operator": "AND", "operands": [
                {"operator": "GTE", "operands": ["startdatetime", f"{day:%Y-%m-%d}"]},
                {"operator": "LTE", "operands": ["startdatetime",
                                                 f"{day + timedelta(days=1):%Y-%m-%d}"]},
                {"operator": "EQ", "operands": ["country_code", "US"]}]}}
    out = []
    try:
        _yfinance()
        from yfinance.data import YfData                  # noqa: WPS433
        with _quiet():
            reply = YfData().post(YAHOO_CALENDAR, body=body,
                                  params={"lang": "en-US", "region": "US"})
        table = reply.json()["finance"]["result"][0]["documents"][0]
        names = [c["label"] for c in table["columns"]]
        for row in (dict(zip(names, r)) for r in table["rows"]):
            at = parse_time(str(row["Event Time"]).replace("Z", "+00:00"))
            if row["Country Code"] == "US" and at:
                # Some names end in ' *'. str() keeps a real 0 a figure.
                out.append((re.sub(r"[\s*]+$", "", str(row["Event"])), at.astimezone(UTC),
                            ff_number(str(row["Actual"]))))
    except Exception as e:                                # noqa: BLE001
        log(f"outcomes: Yahoo calendar unavailable ({type(e).__name__})")
        return []
    return out


def yahoo_actuals(names, when):
    """{part: value} for {part: Yahoo name pattern}, from the rows released
    within two hours of `when` (Forex Factory and Yahoo can differ a little
    on the time)."""
    rows = [(n, v) for n, at, v in yahoo_calendar(when)
            if v is not None and abs(at - when) <= timedelta(hours=2)] if names else []
    out = {}
    for part, pattern in names.items():
        for name, value in rows:
            if re.fullmatch(pattern, name):
                out[part] = int(round(value)) if part == "payrolls" else tidy(value, 1)
                break
    return out


def earnings_rows(ticker):
    """[{when, estimate, reported}] from Yahoo's earnings dates, None when
    Yahoo has no dates (an ETF). Raises when Yahoo could not be read."""
    yf = _yfinance()
    with _quiet():
        df = yf.Ticker(ticker).get_earnings_dates(limit=12)
    if df is None or getattr(df, "empty", True):
        return None

    def num(x):
        try:
            v = float(x)
        except (TypeError, ValueError):
            return None
        return None if v != v else v

    out = []
    for ts, row in df.iterrows():
        out.append({"when": ts.to_pydatetime().astimezone(UTC),
                    "estimate": num(row.get("EPS Estimate")),
                    "reported": num(row.get("Reported EPS"))})
    return out


# ---------------------------------------------------------------
# The market's first reaction
# ---------------------------------------------------------------

def futures_move(when):
    """S&P 500 futures move in % over the MARKET_WINDOW_MIN after `when`:
    from the close of the last bar before the release to the close of the
    bar ending MARKET_WINDOW_MIN later. None until that bar is complete
    (a later bar exists), or if Yahoo has no bars."""
    end = when + timedelta(minutes=MARKET_WINDOW_MIN)
    bars = yahoo_bars(FUTURES, when - timedelta(minutes=30), end + timedelta(minutes=30))
    if not any(t >= end for t, _ in bars):
        return None
    before = [c for t, c in bars if t < when]
    after = [c for t, c in bars if when <= t < end]
    if not before or not after or not before[-1]:
        return None
    return (after[-1] / before[-1] - 1) * 100


def market_word(move):
    """The market's measured first reaction, the tag beside the title."""
    if move is None:
        return ""
    m = tidy(move, 2)
    return ("BULLISH" if m >= BULLISH_PCT else
            "BEARISH" if m <= BEARISH_PCT else "LITTLE REACTION")


def market_row(move):
    return ("S&P fut", "not available" if move is None
            else f"{tidy(move, 2):+.2f}% in {MARKET_WINDOW_MIN} min")


# ---------------------------------------------------------------
# The messages: cards like every other CONGRESS alert (24 Dec 2026)
# ---------------------------------------------------------------

FIGURE_HEAD = ("", "Actual  Exp.")


def figure_row(label, actual, expected="", word=""):
    """One line of the table: label (11, card's column), actual (6), expected
    (5) and a word of at most 8 letters, 32 wide together. Labels stay at 10
    characters or fewer so the column does not move. A 6-character
    forecast (-10.4% for durable goods, 10.05M openings) is one too many next
    to "Stronger": card() then puts the word on its own line, nothing is cut."""
    return label, f"{actual:>6} {expected:>5} {word}".rstrip()


def _word(diff, up, down):
    return up if diff > 0 else down if diff < 0 else "In line"


def percent_row(label, actual, forecast, up="Hotter", down="Cooler", sign=1):
    """`sign` -1 where a higher number is the weaker one (the jobless rate)."""
    fc = ff_number(forecast)
    if fc is None:
        return figure_row(label, f"{actual:.1f}%", "n/a")
    fc = tidy(fc, 1)
    return figure_row(label, f"{actual:.1f}%", f"{fc:.1f}%",
                      _word(sign * tidy(actual - fc, 1), up, down))


def payrolls_row(actual, forecast):
    fc = ff_number(forecast)
    if fc is None:
        return figure_row("Payrolls", f"{actual:+d}K", "n/a")
    diff = actual - fc
    word = ("In line" if abs(diff) <= PAYROLLS_IN_LINE_K
            else _word(diff, "Stronger", "Weaker"))
    return figure_row("Payrolls", f"{actual:+d}K", f"{int(round(fc)):+d}K", word)


def data_row(part, actual, forecast):
    """One line of a DATA message: GDP, 4.3%, 4.3%, In line."""
    _, _, label, _, form, words = DATA[part]
    fc = ff_number(forecast)

    def show(x):
        return {"pct": f"{x:.1f}%", "index": f"{x:.1f}",
                "jobs": f"{round(x):+d}K", "claims": f"{round(x)}K",
                "openings": f"{x / 1000:.2f}M"}[form]
    if fc is None:
        return figure_row(label, show(actual), "n/a")
    diff = tidy(actual - tidy(fc, 1), 1)
    band = {"jobs": PAYROLLS_IN_LINE_K, "claims": CLAIMS_IN_LINE_K,
            "openings": OPENINGS_IN_LINE_K}.get(form, 0)
    if abs(diff) <= band:
        word = "In line"
    elif words == "price":
        word = _word(diff, "Hotter", "Cooler")
    else:
        # More people claiming is the weaker labour market.
        word = _word(-diff if words == "claims" else diff, "Stronger", "Weaker")
    return figure_row(label, show(actual), show(fc), word)


LABELS = {"headline": "Headline", "core": "Core", "yearly": "Yearly",
          "payrolls": "Payrolls", "unemployment": "Jobless", "wages": "Wages",
          **{part: row[2] for part, row in DATA.items()}}


def missing_parts(rel, actual):
    """The listed figures of a release that are not in hand yet. The Fed's
    decision is one piece."""
    if rel["kind"] == "FED":
        return []
    return [p for p in PART_ORDER[rel["kind"]]
            if p in (rel.get("parts") or {}) and p not in (actual or {})]


def outcome_title(rel):
    """CPI, GDP and so on; US DATA when one release time has several."""
    names = {DATA[p][1] for p in rel.get("parts") or {} if p in DATA}
    return names.pop() if rel["kind"] == "DATA" and len(names) == 1 else TITLES[rel["kind"]]


def outcome_sub(rel):
    """What it is and when it came out, always in Singapore time."""
    t = parse_time(rel["when"]).astimezone(SGT)
    at = f"{t:%H:%M} SGT {t.day} {t:%b}"
    what = SUBTITLES.get(rel["kind"])
    return f"{what}{DOT}{at}" if what else f"Released {at}"


def fed_rows(decision, part):
    lo, hi = decision["low"], decision["high"]
    step = decision["change"]
    rows = [("Decision", decision["action"] + (f" {step:.2f}%" if step else "")),
            ("Rate", f"{lo:.2f}-{hi:.2f}%")]
    # Forex Factory gives the top of the range as the forecast.
    fc, prev = ff_number(part.get("forecast")), ff_number(part.get("previous"))
    if fc is None:
        return rows + [("Expected", "n/a")]
    surprise = "In line" if abs(fc - hi) < 0.005 else "Surprise"
    if prev is None:
        return rows + [("Expected", [f"top {fc:.2f}%", surprise])]
    expect = "a hike" if fc > prev else "a cut" if fc < prev else "a hold"
    return rows + [("Expected", [expect, surprise])]


def outcome_message(rel, actual, move, shared=False):
    """`shared`: a bigger release came out at the same minute, so the market's
    move is told in that message only."""
    kind, parts = rel["kind"], rel.get("parts") or {}
    rows = (fed_rows(actual, parts.get("rate") or {}) if kind == "FED"
            else [FIGURE_HEAD])
    for part in PART_ORDER[kind] if kind != "FED" else ():
        if part in missing_parts(rel, actual):
            rows.append((LABELS[part], "no figure yet"))
        if part not in actual or (part in ONLY_IF_LISTED and part not in parts):
            continue
        fc = (parts.get(part) or {}).get("forecast")
        if kind == "DATA":
            rows.append(data_row(part, actual[part], fc))
        elif part == "payrolls":
            rows.append(payrolls_row(actual[part], fc))
        elif part == "unemployment":
            rows.append(percent_row(LABELS[part], actual[part], fc,
                                    "Stronger", "Weaker", sign=-1))
        else:
            rows.append(percent_row(LABELS[part], actual[part], fc))
    if not shared:
        rows += [None, market_row(move)]
    return card(outcome_title(rel), rows, sub=outcome_sub(rel),
                tag="" if shared else market_word(move))


def give_up_message(rel):
    return card(outcome_title(rel), [
        ("Status", f"no official figure {OUTCOME_GIVE_UP_MIN // 60} hours "
                   "after the release")],
        tag="NO FIGURE", sub=outcome_sub(rel), do=f"Check {WHERE[rel['kind']]}.")


def actual_for(rel, have=None):
    """The figures of a release that are not in `have` yet: the official
    source first, then Yahoo's calendar for what it did not give."""
    kind, when = rel["kind"], parse_time(rel["when"])
    if kind == "FED":
        return fed_statement(when)
    want = missing_parts(rel, have)
    if kind == "DATA":
        out = bea_actuals(want, when)
        value = openings_actual(when) if "openings" in want else None
        if value is not None:
            out["openings"] = value
        names = {p: DATA[p][3] for p in DATA if DATA[p][3]}
    else:
        out = bls_actuals(kind, when) or {}
        names = YAHOO_BACKUP[kind]
    out.update(yahoo_actuals({p: names[p] for p in want if p not in out and p in names},
                             when))
    return out or None


def day_keys(rel):
    """One key per figure and New York day of a DATA release, so a time the
    calendar corrects after the message does not send it again. (CPI, PPI and
    jobs have month_key.)"""
    if rel["kind"] != "DATA":
        return []
    day = parse_time(rel["when"]).astimezone(NY)
    return [f"{p}|{day:%Y-%m-%d}" for p in rel.get("parts") or {}]


def run_releases(state, now):
    """Send what is due. Returns an error text for the health stamp, or None."""
    sent = state.setdefault("sent", [])
    gave = state.setdefault("gave_up", [])
    # An official figure, once read, is kept until its message goes out:
    # waiting for Yahoo's futures bars must not cost more BLS requests
    # (25 a day without a key). Review, 16 Dec 2026.
    actuals = state.setdefault("actuals", {})
    error = None
    releases = (state.get("calendar") or {}).get("releases") or {}
    for key in sorted(releases, key=lambda k: releases[k].get("when", "")):
        if key in sent or key in gave:
            continue
        rel = releases[key]
        when = parse_time(rel.get("when"))
        if when is None or rel.get("kind") not in TITLES:
            continue
        if now < when + timedelta(minutes=OUTCOME_DELAY_MIN):
            continue
        month, days = month_key(rel), day_keys(rel)
        if (month and month in sent) or (days and all(d in sent for d in days)):
            sent.append(key)                     # that month or day already went out
            continue
        if now > when + timedelta(hours=OUTCOME_MAX_AGE_H):
            gave.append(key)
            log(f"outcomes: {key} is over {OUTCOME_MAX_AGE_H}h old, dropped")
            continue
        if over_budget():
            log("outcomes: out of time, the rest waits for the next run")
            break
        actual = actuals.get(key)
        if actual is None or missing_parts(rel, actual):
            try:
                found = actual_for(rel, actual)
            except Exception as e:                        # noqa: BLE001
                log(f"outcomes: {key} failed ({type(e).__name__}: {e})")
                found = None
            if found is not None:
                # A figure read earlier stays as it was read.
                actual = actuals[key] = {**found, **(actual or {})}
        if actual is None:
            if now >= when + timedelta(minutes=OUTCOME_GIVE_UP_MIN):
                telegram(give_up_message(rel))
                gave.append(key)
                save_json(STATE_FILE, state)
                error = f"gave up on {key}: no official figure"
                log(f"outcomes: {error}")
            else:
                log(f"outcomes: {key} not published yet, trying again next run")
            continue
        late = missing_parts(rel, actual)
        if late and now < when + timedelta(minutes=DATA_WAIT_MIN):
            log(f"outcomes: {key} waiting for {', '.join(late)}")
            continue
        shared = rel["kind"] == "DATA" and any(
            r.get("when") == rel["when"] and r.get("kind") != "DATA" for r in releases.values())
        move = None if shared else futures_move(when)
        if move is None and not shared and now < when + timedelta(minutes=MARKET_WAIT_MIN):
            log(f"outcomes: {key} waiting for the futures bars")
            continue
        if telegram(outcome_message(rel, actual, move, shared)):
            # A figure named as missing gets no day key: it may come later.
            days = day_keys({**rel, "parts": actual}) if days else []
            sent += [key, *([month] if month else []), *days]
            # Saved at once: a run stopped at its time limit must not send
            # the same message again (review, 24 Dec 2026).
            save_json(STATE_FILE, state)
            log(f"outcomes: {key} sent")
    state["sent"], state["gave_up"] = keep_list(sent), keep_list(gave)
    state["actuals"] = {k: v for k, v in actuals.items()
                        if k not in state["sent"] and k not in state["gave_up"]}
    return error


# ---------------------------------------------------------------
# Earnings results (private: MY_TICKERS)
# ---------------------------------------------------------------

def cache_key(tickers):
    """The key of the sealed earnings cache: from MY_TICKERS and the
    Telegram token together (monitor.secret_key), so neither the list alone
    nor a guess at it opens or checks the cache."""
    return secret_key("earnings cache", tickers)


def load_earnings(state):
    """The earnings cache from a state dict, opened ({} if it cannot be)."""
    return unseal(state.get("earnings"), cache_key(MY_TICKERS)) or {}


_run_started = time.monotonic()


def over_budget():
    return time.monotonic() - _run_started > EARNINGS_BUDGET_S


def eps_text(x):
    return f"-${abs(x):.2f}" if x < 0 else f"${x:.2f}"


def eps_word(reported, estimate):
    if estimate is None:
        return ""
    diff = round(reported, 2) - round(estimate, 2)
    return ("IN LINE" if abs(diff) < EPS_IN_LINE else "BEAT" if diff > 0 else "MISS")


def earnings_message(ticker, reported, estimate, label, move):
    """The result card. `label` is After hours, Pre-market, or Today for a
    report during the session."""
    return card(f"EARNINGS{DOT}{ticker}", [
        ("EPS", eps_text(reported)),
        ("Expected", "no estimate" if estimate is None else eps_text(estimate)),
        (label, "no trades yet" if move is None else f"{tidy(move, 1):+.1f}%"),
    ], tag=eps_word(reported, estimate), sub="Quarterly result")


def _regular(t):
    hm = (t.hour, t.minute)
    return EARNINGS_SESSION_OPEN <= hm < EARNINGS_SESSION_CLOSE


def effective_when(when, now):
    """Yahoo gives 00:00 when it does not know the report time. Then the
    report is taken to belong to the session in which its EPS first shows
    (the run that sees it is within minutes of that): after the close,
    before the open, or during the session. Review, 16 Dec 2026."""
    w = when.astimezone(NY)
    if (w.hour, w.minute) != (0, 0):
        return when
    n = now.astimezone(NY)
    if n.date() > w.date():
        # Not out by that evening's last run: it came after the close
        # (review 3, 16 Dec 2026; it used to be measured from 00:00, a move
        # from before the report).
        hm = EARNINGS_SESSION_CLOSE
    elif n.date() == w.date() and (n.hour, n.minute) >= EARNINGS_SESSION_CLOSE:
        hm = EARNINGS_SESSION_CLOSE
    elif n.date() == w.date() and (n.hour, n.minute) >= EARNINGS_SESSION_OPEN:
        hm = EARNINGS_SESSION_OPEN
    else:
        return when                               # before the open: 00:00 is right
    return datetime(w.year, w.month, w.day, hm[0], hm[1], tzinfo=NY).astimezone(UTC)


def earnings_deadline(when):
    """When to stop waiting for a report's EPS: EARNINGS_GIVE_UP_H after it,
    counted from the close when Yahoo gives no time (00:00), so a report
    after the close gets until the next morning (review 2, 16 Dec 2026).
    A deadline on a weekend (a Saturday report, a Friday-evening one) moves
    to Monday noon New York, since nothing runs at weekends."""
    w = when.astimezone(NY)
    if (w.hour, w.minute) == (0, 0):
        when = datetime(w.year, w.month, w.day, *EARNINGS_SESSION_CLOSE,
                        tzinfo=NY).astimezone(UTC)
    end = (when + timedelta(hours=EARNINGS_GIVE_UP_H)).astimezone(NY)
    if end.weekday() >= 5:
        monday = end.date() + timedelta(days=7 - end.weekday())
        end = datetime(monday.year, monday.month, monday.day,
                       *EARNINGS_WEEKEND_DEADLINE, tzinfo=NY)
    return end.astimezone(UTC)


def earnings_move(ticker, when, now):
    """
    (label, % move) after a report, or (label, None) when no trade after
    the report is in yet. Measured against the last regular close before
    the report, using the latest price after it and before the next regular
    session: the after-hours price for an after-close report, the
    pre-market price for one before the open (Monday's for a weekend
    report). A report during the session: today's price against the
    previous close.
    """
    w = when.astimezone(NY)
    bars = [(t.astimezone(NY), c) for t, c in
            yahoo_bars(ticker, when - timedelta(days=7), now) if t <= now]
    regular = [(t, c) for t, c in bars if t.weekday() < 5 and _regular(t)]
    if w.weekday() < 5 and _regular(w):
        base = [c for t, c in regular if t.date() < w.date()]
        price = [(t, c) for t, c in bars if t >= w and t.date() == w.date()]
        label = "Today"
    else:
        base = [c for t, c in regular if t < w]
        nxt = [t for t, _ in regular if t >= w]
        price = [(t, c) for t, c in bars if t >= w and (not nxt or t < nxt[0])]
        last = price[-1][0] if price else w
        label = ("After hours" if (last.hour, last.minute) >= EARNINGS_SESSION_CLOSE
                 else "Pre-market")
    if not base or not price or not base[-1]:
        return label, None
    return label, (price[-1][1] / base[-1] - 1) * 100


def _ny_day(d):
    return d.astimezone(NY).date().isoformat()


def refresh_earnings(cache, now):
    """
    Once per New York day: which reports fall near today, with Yahoo's
    estimate. A ticker whose lookup fails or comes back empty keeps what
    the last read found (review, 16 Dec 2026: a report found the day before
    used to vanish if its own lookup failed on the day). Stops at the run's
    time budget; the rest is read on the next run. Nothing about a ticker,
    not even a count, is logged.
    """
    cache["tried"] = iso(now)
    old = cache.get("reports") or []
    found, fresh, answered, done = [], set(), 0, True
    for t in sorted(MY_TICKERS):
        if over_budget():
            done = False
            break
        try:
            rows = earnings_rows(yahoo_symbol(t))
        except Exception:                                  # noqa: BLE001
            continue
        answered += 1
        if rows is None:
            continue                                       # keep what we had
        fresh.add(t)
        for r in rows:
            when = r.get("when")
            if when and now - timedelta(hours=EARNINGS_LOOKBACK_H) <= when \
                    <= now + timedelta(hours=EARNINGS_AHEAD_H):
                found.append({"t": t, "when": iso(when), "est": r.get("estimate")})
    keep = [r for r in old if r.get("t") not in fresh
            and parse_time(r.get("when")) is not None
            and parse_time(r["when"]) >= now - timedelta(hours=EARNINGS_LOOKBACK_H)]
    cache["reports"] = sorted(keep + found, key=lambda r: (r["when"], r["t"]))
    if done and answered >= max(1, len(MY_TICKERS) * EARNINGS_MIN_ANSWERED):
        cache["day"] = _ny_day(now)
    log("earnings: dates read")


def run_earnings(state, now):
    """
    Results for MY_TICKERS. Logs nothing per report and keeps everything in
    the sealed cache, re-sealed only when its content changes. (Re-sealing
    every run would hide when a result went out, but grew the repo by about
    125 MB a year: random bytes do not compress. Review 2, 16 Dec 2026, see
    DECISIONS D36.)
    """
    key = cache_key(MY_TICKERS)
    cache = unseal(state.get("earnings"), key) or {}
    before = json.dumps(cache, sort_keys=True)
    tried = parse_time(cache.get("tried"))
    if cache.get("day") != _ny_day(now) and (
            tried is None or now - tried >= timedelta(minutes=EARNINGS_RETRY_MIN)):
        refresh_earnings(cache, now)
    sent = cache.setdefault("sent", [])
    gave = cache.setdefault("gave_up", [])
    for rep in cache.get("reports") or []:
        if over_budget():
            break
        when = parse_time(rep.get("when"))
        t = rep.get("t")
        if when is None or when > now or not t:
            continue
        k = f"{t}|{_ny_day(when)}"
        if k in sent or k in gave:
            continue
        if now > earnings_deadline(when):
            gave.append(k)
            continue
        try:
            rows = earnings_rows(yahoo_symbol(t)) or []
        except Exception:                                  # noqa: BLE001
            continue
        row = next((r for r in rows if r.get("when")
                    and _ny_day(r["when"]) == _ny_day(when)), None)
        if not row or row.get("reported") is None:
            continue
        est = row.get("estimate") if row.get("estimate") is not None else rep.get("est")
        start = effective_when(when, now)
        label, move = earnings_move(yahoo_symbol(t), start, now)
        if move is None and now - start < timedelta(minutes=EARNINGS_MOVE_WAIT_MIN):
            continue
        # outbox=False: a failed send must not be written to the public
        # repo with the ticker in it. Not marked sent, so the next run tries.
        if telegram(earnings_message(t, row["reported"], est, label, move),
                    outbox=False):
            sent.append(k)
    cutoff = _ny_day(now - timedelta(days=EARNINGS_KEEP_DAYS))
    cache["sent"] = [k for k in sent if k.rsplit("|", 1)[-1] >= cutoff]
    cache["gave_up"] = [k for k in gave if k.rsplit("|", 1)[-1] >= cutoff]
    if json.dumps(cache, sort_keys=True) != before or not state.get("earnings"):
        state["earnings"] = seal(cache, key)


# ---------------------------------------------------------------
# One run
# ---------------------------------------------------------------

def run(now=None):
    """One pass. `now` is for tests and dry runs."""
    global _run_started
    _run_started = time.monotonic()
    now = now or datetime.now(UTC)
    flush_outbox()                       # outcome messages only, never earnings
    state = load_json(STATE_FILE, {})
    state = state if isinstance(state, dict) else {}
    before = json.dumps({k: v for k, v in state.items()
                         if k not in ("last_ok", "fail_count", "last_error", "error_at")},
                        sort_keys=True)
    errors = []
    try:
        err = refresh_calendar(state, now)
        if err:
            errors.append(err)
        err = run_releases(state, now)
        if err:
            errors.append(err)
    except Exception as e:                                # noqa: BLE001
        errors.append(f"{type(e).__name__}: {e}")
        log(f"outcomes: run failed: {errors[-1]}")
    # Saved now, before the earnings lookups: if those stopped the run, a
    # message already sent must still be recorded (review, 16 Dec 2026).
    save_json(STATE_FILE, state)
    if MY_TICKERS:
        try:
            run_earnings(state, now)
        except Exception as e:                            # noqa: BLE001
            # The message of an exception here could name a ticker.
            errors.append(f"earnings: {type(e).__name__}")
            log(f"outcomes: earnings failed ({type(e).__name__})")

    changed = json.dumps({k: v for k, v in state.items()
                          if k not in ("last_ok", "fail_count", "last_error", "error_at")},
                         sort_keys=True) != before
    last_ok = parse_time(state.get("last_ok"))
    if errors:
        # Same fields as monitor.stamp(): last_ok stays at the last good run.
        state["last_error"] = "; ".join(errors)[:200]
        state["error_at"] = iso(now)
        state["fail_count"] = int(state.get("fail_count", 0)) + 1
        changed = True
    elif changed or last_ok is None or now - last_ok >= timedelta(minutes=STAMP_EVERY_MIN):
        state["last_ok"] = iso(now)
        state.pop("last_error", None)
        state.pop("error_at", None)
        state["fail_count"] = 0
        changed = True
    if changed:
        save_json(STATE_FILE, state)


# ---------------------------------------------------------------
# Connectivity check (Diagnostics)
# ---------------------------------------------------------------

def connectivity_test():
    print("=== EVENT OUTCOMES CONNECTIVITY TEST ===")
    now = datetime.now(UTC)
    data = fetch_calendar()
    if data is None:
        print("  Forex Factory   FAILED")
    else:
        rel = releases_from_feed(data)
        print(f"  Forex Factory   OK. {len(rel)} tracked release(s) this week")
        for key, r in sorted(rel.items()):
            fc = ", ".join(f"{p} {v['forecast'] or '-'}" for p, v in r["parts"].items())
            print(f"      {key:24} expected: {fc}")
        # A figure on the Monday list that no result covers shows up here.
        gaps = sorted({str(ev.get("title")) for ev in data if wanted(ev) and ev.get("forecast")
                       and str(ev.get("title")).strip().lower() not in TRACKED})
        print(f"      on the Monday list without a result: {', '.join(gaps) or 'none'}")
    ny = now.astimezone(NY)
    ref = month_before(ny.year, ny.month)
    got = bls_fetch([BLS_SERIES["CPI"]["headline"]], ref[0] - 1, ny.year)
    if got is None:
        print("  BLS API         FAILED (or the daily limit was reached)")
    else:
        months = sorted(got.get(BLS_SERIES["CPI"]["headline"], {}))
        print(f"  BLS API         OK ({'v2, key set' if BLS_API_KEY else 'v1, no key'})."
              f" Latest CPI month: {months[-1] if months else 'none'}")
    feed = _get_text(FED_FEED)
    if not feed:
        print("  Fed feed        FAILED")
    else:
        n = len(re.findall(r"fomc statement", feed, re.I))
        print(f"  Fed feed        OK. {n} FOMC statement item(s) listed")
    feed = _get_text(BEA_FEED)
    dates = re.findall(r"<title>(Personal Income and Outlays,.*?)</title>", feed or "")
    print(f"  BEA feed        {'OK. Latest: ' + dates[0] if dates else 'FAILED'}")
    rows = [r for d in range(4) for r in yahoo_calendar(now - timedelta(days=d))]
    print(f"  Yahoo calendar  {'OK' if rows else 'FAILED'}. {len(rows)} US rows in the "
          f"last 4 days, {sum(1 for r in rows if r[2] is not None)} with a figure")
    try:
        bars = yahoo_bars(FUTURES, now - timedelta(days=3), now)
        last = bars[-1][0].isoformat() if bars else "none"
        print(f"  Yahoo {FUTURES}      {'OK' if bars else 'FAILED'}. "
              f"{len(bars)} bars, last {last}")
    except Exception as e:                                # noqa: BLE001
        print(f"  Yahoo {FUTURES}      FAILED ({type(e).__name__})")
    if MY_TICKERS:
        fail = 0
        for t in sorted(MY_TICKERS):
            try:
                earnings_rows(yahoo_symbol(t))
            except Exception:                             # noqa: BLE001
                fail += 1
        # No tickers and no counts: the list is private and this log is
        # public (a count would give away the size of the list).
        print("  Earnings dates  " + ("OK" if not fail else "SOME LOOKUPS FAILED"))
    else:
        print("  Earnings dates  off (MY_TICKERS is not set)")
    print("=== END ===")


def main():
    STATE_DIR.mkdir(exist_ok=True)
    if len(sys.argv) > 1 and sys.argv[1] == "test":
        connectivity_test()
        return
    run()


if __name__ == "__main__":
    main()
