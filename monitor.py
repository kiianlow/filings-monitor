#!/usr/bin/env python3
"""
monitor.py - SEC EDGAR filings monitor

Runs on GitHub Actions. Polls EDGAR for new filings, parses them,
sends filtered alerts to Telegram, and keeps its state in the repo.

Watches: Form 4 (insider buys), Form 144 (proposed sales), Schedule 13D/13G
(5% stakes) and the CNN Fear and Greed level. It is also the shared library
for congress.py, trump.py, earnings.py and events.py: message
formatting, Telegram delivery, state helpers and the heartbeat live here.

Run modes:
    python monitor.py             normal run
    python monitor.py heartbeat   health check, silent when healthy
    python monitor.py feeds       EDGAR feed probe (diagnostics, sends nothing)
    python monitor.py stakes      13D/13G source probe (diagnostics)
    python monitor.py fng         Fear and Greed probe (diagnostics)
    python monitor.py fmtest      posts 3 format test messages
"""

import os
import re
import csv
import json
import time
import sys
import base64
import hashlib
import hmac
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from html import unescape as html_unescape
from xml.etree import ElementTree as ET

import requests

from names_seed import SP500_SEED, NDX_SEED

# ---------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
SEC_USER_AGENT = os.environ.get("SEC_USER_AGENT", "")
FINNHUB_KEY = os.environ.get("FINNHUB_KEY", "")
# Optional, for outcomes.py (16 Dec 2026). Named here so scrub() knows it.
BLS_API_KEY = os.environ.get("BLS_API_KEY", "")

# Prefixed to every outbound message. All bots post to one channel and
# every post shows as "SCOUT", so this is the only source attribution.
SOURCE_TAG = "\U0001F3DB\uFE0F"

# Chat-list header (11 Nov 2026), same style as the rest of the fleet.
# Line 1 is the plain header, line 2 is a row of invisible braille blanks
# that pushes the rest out of the preview, so the SCOUT chat list and the
# notification show only "CONGRESS". The emoji and the full alert follow
# in the body, unchanged.
PREVIEW_HEAD = "CONGRESS"
PREVIEW_BLANK = "\u2800"
PREVIEW_SPACER = 56


def with_preview_head(text):
    """Header + spacer + text. Left unchanged if it would not fit."""
    out = f"{PREVIEW_HEAD}\n{PREVIEW_BLANK * PREVIEW_SPACER}\n{text}"
    return out if len(out.encode("utf-16-le")) // 2 <= 4000 else text

# Only alerts at or above this level reach Telegram.
# Everything else is still written to the CSV for later review.
# Options: "HIGH", "MEDIUM", "LOW"
ALERT_MIN_PRIORITY = "MEDIUM"
PRIORITY_RANK = {"HIGH": 3, "MEDIUM": 2, "LOW": 1}

# Alert thresholds for insider buys
MIN_TRADE_VALUE = 250_000        # was 100k, raised to cut noise
MIN_HOLDING_CHANGE_PCT = 20      # was 10

# A purchase this large alerts regardless of holding change. Without this,
# a very large holder adding a big dollar amount fails the 20% test purely
# because their existing position is enormous.
BIG_TRADE_OVERRIDE = 10_000_000
MIN_MARKET_CAP = 300_000_000

# Form 144 sell notices are very common and mostly routine.
# Raised from 5M on 25 Sep 2026. At 5M, 57 notices a week would have buzzed
# (about 8 a day). At 25M it was about 2 a day (100 in 16 Nov-15 Dec 2026).
# Raised to 100M on 16 Dec 2026 by Kiian ("proposed sales only at $100M and
# up"), and only in names that matter (see "Names that matter" below).
FORM144_MIN_VALUE = 100_000_000

# ---- 13D / 13G stake disclosures ----
# These are the only filings in the system with a real timing gap. A stake
# crossing 5% must be disclosed within days, and small caps routinely sit
# unnoticed for a week or more before anyone writes about them.
#
# The market cap floor does NOT apply here on purpose. The interesting ones
# are micro caps, which the $300M floor would have excluded.
STAKE_MIN_PERCENT = 5.0

# Routine institutional filings. Vanguard crossing 5% in something is not
# news; it is index rebalancing. Anyone NOT on this list is worth a look.
INSTITUTIONAL = [
    "vanguard", "blackrock", "state street", "fmr llc", "fidelity",
    "geode capital", "t. rowe price", "t rowe price", "capital research",
    "capital world", "capital international", "wellington", "invesco",
    "northern trust", "bank of new york", "bny mellon", "jpmorgan",
    "j.p. morgan", "morgan stanley", "goldman sachs", "ubs group",
    "credit suisse", "deutsche bank", "barclays", "hsbc", "citigroup",
    "charles schwab", "dimensional fund", "franklin resources",
    "amvescap", "aberdeen", "janus henderson", "nuveen", "teachers insurance",
    "tiaa", "prudential", "allianz", "axa ", "legal & general",
    "norges bank", "california public employees", "vaneck", "wisdomtree",
    "susquehanna", "citadel advisors", "point72", "millennium management",
    "two sigma", "renaissance technologies", "de shaw", "d. e. shaw",
    "aqr capital", "bridgewater", "man group", "marshall wace",
    "royal bank of canada", "toronto dominion", "bank of montreal",
    "sumitomo", "mitsubishi ufj", "nomura", "mizuho",
]


def is_institutional(name):
    n = (name or "").lower()
    return any(inst in n for inst in INSTITUTIONAL)

# Cluster detection
CLUSTER_WINDOW_DAYS = 14
CLUSTER_MIN_INSIDERS = 2

# A cluster alerts once when it forms, then at most once more if it grows to
# CLUSTER_BIG_MILESTONE insiders, then stays quiet for CLUSTER_COOLDOWN_DAYS.
# Before this, every extra buy inside the window re-fired the same cluster.
# Banco Bradesco (BBD) had 20 insiders buy on one day, filed over several
# days, and buzzed 19 times in a week.
CLUSTER_COOLDOWN_DAYS = 7
CLUSTER_BIG_MILESTONE = 5

# A cluster only alerts once the insiders' combined buying in the window
# reaches this many dollars. Added 18 Nov 2026: clusters had no dollar floor
# and were the largest source of pings (188 in 30 days, all HIGH). A quarter
# of them totalled under $62K, e.g. a $17K buy completing an $89K cluster.
# Replayed over data/buys.csv: 191 alerts in 30 days become 106 at $250K.
# The figure matches MIN_TRADE_VALUE, the floor a single buy must clear.
# A cluster below the floor is still written to buys.csv, does not start the
# cooldown, and alerts later if more buying lifts it over the floor.
# Set to 0 to go back to the old behaviour.
CLUSTER_MIN_TOTAL = 250_000

# Trades only. 8-K and late-filing (NT) alerts were the bulk of the noise,
# none of them are a buy or a sell, and their handlers were removed on
# 18 Nov 2026 after sitting unused since mid September (git history has them).
# 5% stake alerts (13D / 13G) are back on, but restricted to the watchlist
# below. The raw feed is dominated by amendments to existing institutional
# positions; filtering to notable filers removes almost all of that noise
# while keeping the filings people actually care about.
STAKES_ENABLED = True
STAKES_NOTABLE_ONLY = True

# Names that always alert, at HIGH, regardless of size or holding change.
#
# Matched as lowercase substrings against the filer or insider name, so
# "buffett" catches "Buffett Warren E" and "berkshire" catches every Berkshire
# entity. Add or remove freely; this is the main dial for who you hear about.
NOTABLE_FILERS = [
    # Berkshire
    "berkshire hathaway", "buffett",
    # Activist and famous funds
    "pershing square", "ackman", "icahn", "elliott investment",
    "elliott management", "third point", "daniel loeb", "starboard value",
    "trian fund", "trian partners", "nelson peltz", "valueact",
    "jana partners", "engine capital", "engaged capital", "sachem head",
    "corvex", "glenview capital", "marcato capital", "legion partners",
    # Well-known managers
    "greenlight capital", "einhorn", "appaloosa", "tepper david",
    "david tepper", "baupost",
    "klarman", "scion asset", "burry", "duquesne", "druckenmiller",
    "soros fund", "tiger global", "coatue", "lone pine capital",
    "viking global", "pointstate", "altimeter capital", "himalaya capital",
    "greenhaven road", "abrams capital",
    # Founders and executives. SEC filings write names surname first.
    "musk elon", "elon musk", "bezos jeffrey", "jeff bezos",
    "zuckerberg mark", "huang jen hsun", "jensen huang", "dell michael",
    "ellison lawrence", "larry ellison", "cook timothy", "tim cook",
    "page lawrence", "brin sergey", "schmidt eric", "nadella satya",
    "pichai sundar", "benioff marc", "chesky brian", "karp alexander",
    "woodman nicholas", "gates william", "bill gates",
    "bill and melinda gates", "walton jim", "walton alice",
    "walton s robson", "walton samuel robson", "koch industries",
    "koch charles", "charles koch", "thiel peter", "peter thiel",
]

# Whole-word matching. The old substring match flagged two of 649 real
# insiders wrongly on 25 Sep 2026: "Edell Michael" contains "dell michael",
# and "Huang Jen-Chau" matched "huang jen" (Jensen Huang files as Huang Jen
# Hsun). Bare surnames like "walton", "koch" and "lone pine" were replaced
# with full names because notable_in_text scans an entire filing page, where
# a bare word can be an address or a passing mention.
# "tepper" went the same way on 16 Dec 2026: it also matched "Goldman Tepper
# Leslie", an insider at another company, whose $14K and $0 buys went out at
# HIGH. David Tepper's fund is still covered by "appaloosa".
_NOTABLE_FILER_RE = re.compile(
    r"\b(" + "|".join(re.escape(n) for n in NOTABLE_FILERS) + r")\b")


def _norm_person(text):
    """Lowercase, '&' to 'and', and punctuation to spaces, so
    'Bill & Melinda Gates' and 'Gates William H. III' compare cleanly."""
    s = str(text or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    return re.sub(r"\s+", " ", s)


def is_notable(name):
    """True if this filer or insider is on the watchlist."""
    return bool(_NOTABLE_FILER_RE.search(_norm_person(name)))


def notable_in_text(text):
    """
    Scan a whole filing page for a watchlist name.

    The 'Filed by' parser fails on plenty of layouts, leaving the filer as
    'see filing'. Searching the raw page catches those cases rather than
    silently dropping a filing we care about.
    """
    if not text:
        return ""
    m = _NOTABLE_FILER_RE.search(_norm_person(re.sub(r"<[^>]+>", " ", text)))
    return m.group(1) if m else ""


# ---------------------------------------------------------------
# Names that matter (16 Dec 2026)
# ---------------------------------------------------------------
#
# Kiian, 16 Dec 2026: insider buys, clusters and proposed sales kept
# reaching him for names "nobody cares about" (PDD, CMP, a Gladstone fund),
# while turning the list down to the Nasdaq-100 alone would lose famous S&P
# 500 names. So a stock now reaches Telegram only if it is
#   - in the S&P 500 or the Nasdaq-100 (public lists, refreshed monthly
#     into state/index_members.json; names_seed.py until the first refresh),
#   - one of the big US-listed foreign names in FOREIGN_NAMES below,
#   - or in MY_TICKERS, a GitHub secret with his holdings and watchlist,
# or the filer is on NOTABLE_FILERS (any company). The size rules still
# apply on top. Anything that fails this test is still written to
# data/alerts.csv at LOW, like any other alert that stays off the phone.
# 13D/13G stakes are not affected (they were already famous filers only).
#
# The repo is public. MY_TICKERS is never written to code, state or logs,
# and an alert sent only because a stock is on it is logged at LOW, so the
# public alerts.csv cannot be used to work out his list.

def ticker_key(ticker):
    """One spelling per share class: 'BF.B', 'BF/B', 'BF-B' and 'bfb' all
    become 'BFB', so the lists match whatever form a filing uses."""
    return re.sub(r"[^A-Z0-9]", "", str(ticker or "").upper())


def parse_symbols(raw):
    """MY_TICKERS as given in the secret: comma, semicolon, space or line
    separated, any case. Returns the symbols as written, upper case, with a
    share-class separator kept ('BF.B'), for lookups and messages."""
    out = set()
    for part in re.split(r"[,;\s]+", str(raw or "")):
        sym = re.sub(r"[^A-Z0-9./\-]", "", part.upper()).strip("./-")
        if sym:
            out.add(sym)
    return frozenset(out)


def parse_tickers(raw):
    """The same list as ticker_key() values, for matching filings."""
    return frozenset(k for k in (ticker_key(s) for s in parse_symbols(raw)) if k)


MY_TICKERS = parse_tickers(os.environ.get("MY_TICKERS", ""))

# Sealed state (16 Dec 2026, after review). What outcomes.py must remember
# about MY_TICKERS stocks (their earnings schedule and what was sent) is
# kept in its public state file encrypted: HMAC-SHA256 as the keystream,
# then an HMAC tag (standard library only). The key comes from MY_TICKERS
# and the Telegram token together, so a guessed list of tickers is not
# enough to check against it. The text is padded to a multiple of SEAL_PAD
# bytes so its length says little. (The filings monitor stores nothing
# about those stocks: see private_cluster_due.)
SEAL_PAD = 2048


def secret_key(label, tickers=None):
    """32 bytes for one sealed field. Changes when MY_TICKERS or the
    Telegram token changes; the field is then rebuilt from scratch."""
    names = ",".join(sorted(MY_TICKERS if tickers is None else tickers))
    return hashlib.sha256(f"filings-monitor {label} v2|{names}|{TELEGRAM_TOKEN}"
                          .encode()).digest()


def _keystream(key, nonce, n):
    out, block = b"", 0
    while len(out) < n:
        out += hmac.new(key, nonce + block.to_bytes(4, "big"), hashlib.sha256).digest()
        block += 1
    return out[:n]


def seal(obj, key):
    """Base64 text for a public state file; see 'Sealed state' above."""
    enc = hmac.new(key, b"enc", hashlib.sha256).digest()
    mac = hmac.new(key, b"mac", hashlib.sha256).digest()
    plain = json.dumps(obj, sort_keys=True).encode()
    plain += b" " * (-len(plain) % SEAL_PAD)
    nonce = os.urandom(16)
    ct = bytes(a ^ b for a, b in zip(plain, _keystream(enc, nonce, len(plain))))
    tag = hmac.new(mac, nonce + ct, hashlib.sha256).digest()
    return base64.b64encode(nonce + ct + tag).decode()


def unseal(text, key):
    """The sealed object, or None if missing, damaged or another key."""
    if not text:
        return None
    try:
        raw = base64.b64decode(str(text), validate=True)
    except (ValueError, TypeError):
        return None
    if len(raw) < 48:
        return None
    nonce, ct, tag = raw[:16], raw[16:-32], raw[-32:]
    enc = hmac.new(key, b"enc", hashlib.sha256).digest()
    mac = hmac.new(key, b"mac", hashlib.sha256).digest()
    if not hmac.compare_digest(tag, hmac.new(mac, nonce + ct, hashlib.sha256).digest()):
        return None
    plain = bytes(a ^ b for a, b in zip(ct, _keystream(enc, nonce, len(ct))))
    try:
        return json.loads(plain)
    except ValueError:
        return None

# Big foreign companies listed in the US (shares or ADRs) that are in
# neither index. Chosen 16 Dec 2026: roughly the largest by market value
# (about $40B and up). Many foreign issuers file no Form 4 at all, but some
# do, and a few file Form 144s. A smaller foreign name that matters to Kiian
# belongs in MY_TICKERS, which is private. Over-the-counter names are left
# out on purpose. ASML, ARM, MELI, SHOP and PDD are Nasdaq-100 members in
# Dec 2026 and are repeated here so a change in the index does not drop them.
FOREIGN_NAMES = (
    # Asia
    "TSM", "BABA", "PDD", "JD", "BIDU", "NTES", "TCOM", "TM", "SONY",
    "MUFG", "SMFG", "HDB", "IBN", "INFY",
    # Europe
    "ASML", "ARM", "SAP", "NVO", "AZN", "NVS", "SNY", "GSK", "SHEL", "BP",
    "TTE", "UL", "DEO", "BUD", "HSBC", "UBS", "SAN", "ING", "RACE", "SPOT",
    # Canada
    "SHOP", "RY", "TD", "BMO", "BNS", "ENB", "CNQ", "CP", "CNI",
    # Latin America and Australia
    "MELI", "NU", "ITUB", "VALE", "PBR", "BHP", "RIO",
)

# Monthly refresh of the two index lists, see refresh_index_members().
INDEX_REFRESH_DAYS = 30
INDEX_RETRY_HOURS = 6         # after a failed refresh, not every 5 minutes
SP500_MIN = 480               # fewer rows means the page changed, keep the old
NDX_MIN = 95                  # the same for the Nasdaq-100 (100 or 101 rows)
SP500_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
# Wikipedia's Nasdaq-100 article lost its member table in 2026; Nasdaq's
# own list answers the same plain request earnings.py already makes.
NDX_URL = "https://api.nasdaq.com/api/quote/list-type/nasdaq100"
# A plain description of this bot, never the SEC_USER_AGENT (which carries
# a real name and email and is meant for the SEC only).
LIST_USER_AGENT = "filings-monitor/1.0 (monthly index list refresh)"
BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/126.0.0.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
}


FORMS = ["4", "144"] + (["SC 13D", "SC 13G"] if STAKES_ENABLED else [])

# EDGAR's getcurrent does prefix matching on `type`, but it chokes on the
# letter after the number: "SC 13D" returns nothing while "SC 13" returns
# both 13D and 13G. So we query the prefix and sort the results out using
# the form name that appears in each entry's title.
#
#   query string  ->  which watched forms it can produce
FEED_QUERIES = [
    ("4", ["4"]),
    ("144", ["144"]),
] + ([("SCHEDULE+13", ["SC 13D", "SC 13G"])] if STAKES_ENABLED else [])

# EDGAR does NOT call these "SC 13D" and "SC 13G". Its atom titles read
# "SCHEDULE 13D/A" and "SCHEDULE 13G/A". Querying the wrong name returns a
# clean empty feed rather than an error, which is why this went unnoticed.
# Confirmed by pulling the untyped feed and counting the form names present:
#   {'4': 88, '3': 4, 'SCHEDULE 13G/A': 2, '144': 2, 'SCHEDULE 13D/A': 4}
#
# Note EDGAR uses BOTH conventions: "SC 13E3" exists alongside "SCHEDULE 13D".
FORM_TITLES = {
    "4":       ["4"],
    "144":     ["144"],
    "SC 13D":  ["SCHEDULE 13D", "SC 13D"],
    "SC 13G":  ["SCHEDULE 13G", "SC 13G"],
}

# If the typed query ever returns nothing, fall back to the untyped feed,
# which is proven to contain these filings mixed in with everything else.
UNTYPED_FEED = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent"
                "&type=&company=&dateb=&owner=include&count=100&output=atom")


def title_to_form(title, produces):
    """Map an atom title's form name onto whichever watched form it is."""
    actual = title.split(" - ", 1)[0].strip() if " - " in title else ""
    for form in produces:
        for prefix in FORM_TITLES.get(form, [form]):
            if actual.startswith(prefix):
                return form, actual
    return None, actual

# A filing with no ticker is not actionable, so it is logged but never pushed.
REQUIRE_TICKER = True
FEED_COUNT = 100

# EDGAR's feed shows only the newest FEED_COUNT filings of a form. At the US
# close Form 4s arrive at 60 to 70 every five minutes, so after a delayed run
# (the longest gap in 45 days was 81 minutes) the older ones had already
# scrolled off and were never seen. When a whole page is new, discovery now
# reads further pages, up to this many, until it meets a filing it knows.
FEED_MAX_PAGES = 4

MAX_FILINGS_PER_RUN = 120
MAX_ALERTS_PER_RUN = 25

# Stop starting new work after this many seconds. The job is killed at 20
# minutes (monitor.yml), and a killed job saves nothing: no seen list, no
# queue, no commit, so every alert it had sent went out again on the next
# run. On a slow SEC day one fetch can take about 95 seconds (3 tries at 30)
# and one filing makes several fetches, so the check is between filings and
# the job limit leaves 10 minutes for the one in progress, setup and the
# commit. What is left stays queued for the next run. Added 18 Nov 2026.
RUN_BUDGET_SECONDS = 10 * 60
RUN_STARTED = time.monotonic()


def over_budget():
    return time.monotonic() - RUN_STARTED > RUN_BUDGET_SECONDS
SEEN_MAX = 20_000
SEC_DELAY = 0.15          # SEC allows 10 requests per second

# A filing whose documents could not be downloaded (SEC timeout, 5xx) goes
# back on the queue and is tried again on later runs, this many times in all.
# Before 18 Nov 2026 one failed download marked the filing seen for good.
MAX_FILING_TRIES = 3

# A newly added feed cannot be "broken" before it has had time to report.
# 13G in particular clusters around quarter ends and can be quiet for days.
FEED_GRACE_HOURS = 72

# Feeds whose source is known-unresolved. Add a form name here to keep it
# being attempted while stopping the heartbeat from reporting it, so a known
# issue does not produce a daily alarm that trains you to ignore alarms.
SUPPRESS_STALE = set()

# Paths inside the repo
ROOT = Path(__file__).resolve().parent
STATE_DIR = ROOT / "state"
DATA_DIR = ROOT / "data"
SEEN_FILE = STATE_DIR / "seen.json"
QUEUE_FILE = STATE_DIR / "queue.json"
HEALTH_FILE = STATE_DIR / "health.json"
FIRST_SEEN_FILE = STATE_DIR / "first_seen.json"
ALERTS_CSV = DATA_DIR / "alerts.csv"
BUYS_CSV = DATA_DIR / "buys.csv"
# S&P 500 and Nasdaq-100 members, refreshed monthly (16 Dec 2026).
INDEX_FILE = STATE_DIR / "index_members.json"

ALERTS_HEADER = ["timestamp", "type", "ticker", "company", "headline",
                 "value_usd", "lag_days", "link", "priority"]
BUYS_HEADER = ["timestamp", "trade_date", "ticker", "company", "insider",
               "role", "shares", "price", "value_usd", "holding_change_pct",
               "accession"]

session = requests.Session()
alerts_sent = 0


# ---------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------

def scrub(text):
    """
    Remove credentials from text that is about to be printed.

    The repo is public, so its Actions logs are public too. A requests error
    message contains the full URL, and the Telegram URL contains the bot
    token. GitHub masks known secret values, but that is the only thing that
    was standing between a network error and a leaked token.
    """
    s = str(text)
    for secret in (TELEGRAM_TOKEN, FINNHUB_KEY, BLS_API_KEY):
        if secret:
            s = s.replace(secret, "***")
    s = re.sub(r"/bot\d+:[A-Za-z0-9_-]+", "/bot***", s)
    # The BLS key travels in a JSON body as "registrationkey" (16 Dec 2026).
    s = re.sub(r"\b(registrationkey)[\"':=\s]+[^\s,'\"}&]+", r"\1=***", s, flags=re.I)
    return re.sub(r"\b(token|key|apikey)=[^&\s'\"]+", r"\1=***", s, flags=re.I)


def log(msg):
    print(f"[{datetime.now(timezone.utc).strftime('%H:%M:%S')}] {scrub(msg)}",
          flush=True)


class FetchFailed(Exception):
    """A document a handler needs could not be downloaded. Try again later."""


def ensure_files():
    STATE_DIR.mkdir(exist_ok=True)
    DATA_DIR.mkdir(exist_ok=True)
    for path, header in ((ALERTS_CSV, ALERTS_HEADER), (BUYS_CSV, BUYS_HEADER)):
        if not path.exists():
            with path.open("w", newline="", encoding="utf-8") as f:
                csv.writer(f).writerow(header)
    for path, default in ((SEEN_FILE, []), (QUEUE_FILE, []), (HEALTH_FILE, {})):
        if not path.exists():
            path.write_text(json.dumps(default))


def prune_csv(path, header, days, date_col="timestamp"):
    """
    Keep a CSV to a rolling window so the repo and the reads stay small.

    Written with csv.reader, not DictReader. The alerts file on disk still has
    an older 8-column header while newer rows carry 9 values, because the
    priority column was added to the code without rewriting the file. With
    DictReader the extra value landed under a None key and DictWriter raised
    "dict contains fields not in fieldnames: None", which crashed every run
    before state could be committed.

    Rows are now read positionally, the timestamp is located by name in the
    file's own header, and every row is written back padded or trimmed to the
    canonical header. That also repairs the stale header on disk.
    """
    if not path.exists():
        return
    with path.open(newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    if not rows:
        return

    file_header, body = rows[0], rows[1:]
    try:
        ts_idx = file_header.index(date_col)
    except ValueError:
        ts_idx = 0

    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    kept = []
    for r in body:
        if not r:
            continue
        keep = True
        try:
            d = datetime.fromisoformat(r[ts_idx])
            if d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)
            keep = d >= cutoff
        except (ValueError, IndexError):
            keep = True          # unreadable date, keep rather than lose it
        if keep:
            width = len(header)
            kept.append((r + [""] * width)[:width])

    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(kept)


def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def save_json(path, obj):
    """Write to a temporary file, then swap it in, so a run that is killed
    half way through a write can never leave a truncated state file."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=0))
    os.replace(tmp, path)


class Ledger:
    """
    A "have I handled this already" list that remembers the order things
    were added, so that trimming it drops the oldest entries.

    congress.py and trump.py used to keep theirs as a Python set and save
    `list(seen)[-N:]`. A set has no order, so once the cap was reached that
    would have thrown away random entries, and thrown-away entries come back
    as brand new filings.
    """

    def __init__(self, path, cap):
        self.path, self.cap = path, cap
        raw = load_json(path, [])
        self.items = [x for x in raw if isinstance(x, str)] if isinstance(raw, list) else []
        self._set = set(self.items)

    def __contains__(self, key):
        return key in self._set

    def __len__(self):
        return len(self.items)

    def add(self, key):
        if key not in self._set:
            self._set.add(key)
            self.items.append(key)

    def save(self):
        save_json(self.path, self.items[-self.cap:])


def append_csv(path, row):
    with path.open("a", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow(row)


def money(n):
    try:
        n = float(n)
    except (TypeError, ValueError):
        return "n/a"
    if n >= 1e9:
        return f"${n/1e9:.2f}B"
    if n >= 1e6:
        return f"${n/1e6:.2f}M"
    if n >= 1e3:
        return f"${round(n/1e3):,.0f}K"
    return f"${n:.0f}"


def dmy(date_str):
    """'2026-11-20' or '11/20/2026' -> '20 Nov'. Anything else unchanged.
    The US form was added 18 Nov 2026: Form 144 gives the sale date that
    way, and it was shown as '11/20/2026' beside every other date's '20 Nov'."""
    if not date_str:
        return ""
    s = str(date_str).strip()
    for fmt_, n in (("%Y-%m-%d", 10), ("%m/%d/%Y", 10)):
        try:
            d = datetime.strptime(s[:n], fmt_)
        except ValueError:
            continue
        return f"{d.day} {d.strftime('%b')}"
    return str(date_str)


def days_between(a, b):
    try:
        d1 = datetime.strptime(str(a)[:10], "%Y-%m-%d")
        d2 = datetime.strptime(str(b)[:10], "%Y-%m-%d")
        return (d2 - d1).days
    except ValueError:
        return ""


def num(n):
    try:
        return f"{float(str(n).replace(',', '')):,.0f}"
    except (TypeError, ValueError):
        return str(n)


def esc(s):
    """Telegram HTML mode requires these three escaped."""
    return (str(s).replace("&", "&amp;")
                  .replace("<", "&lt;")
                  .replace(">", "&gt;"))


# Telegram guesses a programming language for any code block with no
# language set, then colours it as code: numbers turn red, and words like
# ACTION, DATE and NOT turn red when it guesses SQL. The colour meant
# nothing and changed from alert to alert. Declaring the block as plain
# text stops the guessing. Found 26 Oct 2026.
BOX_LANG = "plaintext"


# Widest line in a box, in characters. Added 18 Nov 2026. A longer line was
# wrapped by Telegram back to the left edge, which broke the columns and
# could split a number. Long values now wrap here instead, onto an indented
# line under their own column, breaking only between words. 38 leaves every
# line that was already 38 or shorter exactly as it was (the halt time line
# is 37), and wraps only lines no phone shows in one row. Lower it if lines
# still wrap on your phone.
BOX_WIDTH = 38


def _pack(parts, room):
    """Greedy-pack pieces (each carrying its leading spaces) into lines. A
    line never starts with the ' · ' that joined it to the previous one."""
    lines, cur = [], ""
    for part in parts:
        if cur and len(cur) + len(part) > room:
            lines.append(cur)
            cur = part.lstrip()
            if cur.startswith("· "):
                cur = cur[2:]
        else:
            cur += part
    lines.append(cur)
    return lines


def _wrap_value(value, room):
    """Lines of at most `room` characters. Breaks after a comma or before a
    bracket first, so list items ("Fear & Greed") and bracketed times
    ("(02:05 SGT 18 Nov)") stay whole; a piece still too long breaks between
    words. Spacing inside a line is kept. A single word longer than `room`
    stays whole."""
    value = str(value)
    if room < 8 or len(value) <= room:
        return [value]
    by_word = _pack(re.findall(r" *\S+", value), room)
    chunks = re.split(r"(?<=,)(?= )|(?= \()|(?= · )", value)
    by_chunk = []
    for line in _pack(chunks, room):
        by_chunk += ([line] if len(line) <= room
                     else _pack(re.findall(r" *\S+", line), room))
    # the tidier break only when it costs no extra line
    return by_chunk if len(by_chunk) <= len(by_word) else by_word


# ---------------------------------------------------------------
# Cards (18 Nov 2026): the same shape as the OPTIONS bot, which shares
# the SCOUT channel:
#
#   <b>TITLE · TICKER</b> · tag           one bold line, scannable
#   subtitle                              what it is, in plain words
#   Label      value                      the numbers, aligned, plaintext
#   <b>Do:</b> one instruction            only where there is something to do
#   <i>note</i>                           context, caveats
#   Open SEC filing                       a short tappable link
#
# House rules kept: no emoji in the title or the block (the bank tag that
# starts every message is the only one), the block is marked plaintext so
# Telegram does not colour it, all times Singapore.
# ---------------------------------------------------------------

CARD_WIDTH = 32          # widest block line; the OPTIONS bot uses the same
CARD_LABEL = 11          # label column, including the gap
DOT = " · "
HEADING = object()       # card row value that makes the label a heading


def _card_body(rows, wrap=True):
    """Aligned 'Label      value' lines. A row is (label, value), where value
    is text or a list of parts joined with ' · '; a row of None is a blank
    line; (label, HEADING) is a section heading. Rows whose value is empty
    or None are dropped, so missing data never shows as a stray label. A
    label too long for the column gets a line of its own."""
    items = []
    for row in rows:
        if row is None:
            items.append(None)
            continue
        label, value = row
        if value is HEADING:
            items.append((label, None))
            continue
        if value is None:
            continue
        parts = value if isinstance(value, list) else [value]
        text = DOT.join(str(p) for p in parts if p not in ("", None))
        if text:
            items.append((label, text))
    longest = max((len(r[0]) for r in items if r and r[1] is not None),
                  default=0)
    col = min(max(CARD_LABEL, longest + 1), 14)
    room = CARD_WIDTH - col
    out = []
    for row in items:
        if row is None:
            if out and out[-1] != "":
                out.append("")
            continue
        label, text = row
        if text is None:
            out.append(label)
            continue
        lines = _wrap_value(text, room) if wrap else [text]
        if len(label) >= col:
            out.append(label)
            out += [" " * col + ln for ln in lines]
        else:
            out.append(f"{label:<{col}}{lines[0]}")
            out += [" " * col + ln for ln in lines[1:]]
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out)


def link_html(url, text):
    """A short tappable link in place of a long raw address."""
    href = str(url).replace("&", "&amp;").replace('"', "&quot;")
    return f'<a href="{href}">{esc(text)}</a>'


def card(title, rows, tag="", sub="", do="", note="", link="",
         link_text="Open", wrap=True, why=""):
    head = f"<b>{esc(title)}</b>"
    if tag:
        head += f"{DOT}{esc(tag)}"
    out = [head]
    if sub:
        out.append(esc(sub))
    body = _card_body(rows, wrap)
    if body:
        out.append(f'<pre><code class="language-{BOX_LANG}">{esc(body)}'
                   "</code></pre>")
    if why:
        # "Why it matters" (16 Dec 2026), insider buys only, when there is
        # something to say. Same bold-label form as the Do line.
        out.append(f"<b>Why:</b> {esc(why)}")
    if do:
        out.append(f"<b>Do:</b> {esc(do)}")
    if note:
        out.append(f"<i>{esc(note)}</i>")
    if link:
        out.append(link_html(link, link_text))
    return "\n".join(out)


def short_message(title, lines):
    """
    The short form Kiian asked for on 16 Dec 2026, for Fear & Greed only: a
    bold title, a blank line, then the fact. No block, no note, no link.
    Event outcomes and earnings results used it too until 24 Dec 2026; they
    are cards now, like every other alert.

        <b>FEAR & GREED</b>

        Extreme Fear -> Fear

    telegram() still adds the CONGRESS header and the bank tag.
    """
    body = "\n".join(esc(ln) for ln in lines if ln)
    return f"<b>{esc(title)}</b>\n\n{body}" if body else f"<b>{esc(title)}</b>"


def priority_tag(priority, watchlist=False):
    return priority + (f"{DOT}★ WATCHLIST" if watchlist else "")


def box(title, rows, link="", footer="", lang=None, wrap=True):
    """
    The pre-18 Nov 2026 layout, kept for `python monitor.py fmtest`. Every
    alert now uses card() above. Renders a monospace block so labels line
    up:

        INSIDER BUY
        TICKER   NVDA
        PERSON   Colette Kress
        ACTION   BUY (open market, own
                 money)

    wrap=False keeps every row on one line however long (the events digest,
    which is laid out one line per event by request).
    """
    rows = [(k, v) for k, v in rows if v not in ("", None)]
    width = max((len(k) for k, _ in rows), default=0)
    room = BOX_WIDTH - width - 2
    lines = []
    for k, v in rows:
        parts = _wrap_value(v, room) if wrap else [str(v)]
        lines.append(f"{k.ljust(width)}  {parts[0]}")
        lines += [f"{'':{width}}  {p}" for p in parts[1:]]
    body = "\n".join(lines)
    lang = BOX_LANG if lang is None else lang
    if lang:
        out = (f'{esc(title)}\n<pre><code class="language-{lang}">'
               f"{esc(body)}</code></pre>")
    else:
        out = f"{esc(title)}\n<pre>{esc(body)}</pre>"
    if footer:
        out += f"\n{esc(footer)}"
    if link:
        out += f"\n{esc(link)}"
    return out


# ---------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------

def fetch(url, tries=3, is_sec=True, extra_headers=None):
    headers = {"User-Agent": SEC_USER_AGENT, "Accept-Encoding": "gzip, deflate"}
    if extra_headers:
        headers.update(extra_headers)
    wait = 1.0
    for attempt in range(1, tries + 1):
        if is_sec:
            time.sleep(SEC_DELAY)
        try:
            r = session.get(url, headers=headers, timeout=30)
        except requests.RequestException as e:
            if attempt == tries:
                log(f"  fetch failed after {tries}: {url} :: {e}")
                return None
            time.sleep(wait)
            wait *= 2
            continue

        if r.status_code == 200:
            return r.text
        if r.status_code == 403:
            log(f"  BLOCKED 403: {url}")
            return None
        if r.status_code == 429 or r.status_code >= 500:
            if attempt == tries:
                log(f"  HTTP {r.status_code} after retries: {url}")
                return None
            retry_after = r.headers.get("Retry-After")
            time.sleep(min(float(retry_after) if retry_after else wait, 20))
            wait *= 2
            continue
        log(f"  HTTP {r.status_code}: {url}")
        return None
    return None


# ---------------------------------------------------------------
# Telegram delivery
# ---------------------------------------------------------------
#
# Before 18 Nov 2026 a message was tried once. If Telegram was slow, rate
# limited or briefly down, the alert was gone: the filing or halt was already
# marked seen, so nothing ever sent it again and nothing reported the loss.
#
# Now each message is tried up to TELEGRAM_TRIES times. If it still cannot be
# delivered it is saved in an outbox file and sent at the start of a later
# run, marked as delayed. Each module has its own outbox file, because two
# workflows writing one state file collide on git push.

TELEGRAM_TRIES = 3
OUTBOX_MAX = 50               # messages kept per module
OUTBOX_MAX_AGE_H = 48         # older than this is dropped, it is no longer news
# "halts" left on 16 Dec 2026 when Kiian removed the trading halts module.
OUTBOX_MODULES = ("monitor", "congress", "trump", "earnings", "events", "outcomes")
SGT = timezone(timedelta(hours=8))

# Which module's outbox to use. Worked out from the script that was started
# (congress.py -> "congress"). Tests set it directly.
OUTBOX_NAME = None
# The heartbeat workflow is read-only and never commits state, so an outbox
# written there would simply vanish. heartbeat() turns this off.
OUTBOX_ENABLED = True
# Set once a message has failed every try in this run. Later messages in the
# same run go straight to the outbox instead of each waiting a minute.
_telegram_down = False


def outbox_path():
    name = OUTBOX_NAME or Path(sys.argv[0] or "monitor").stem
    if name not in OUTBOX_MODULES:
        name = "monitor"
    return STATE_DIR / f"outbox_{name}.json"


def _plain(text):
    """The message with its HTML removed, for when Telegram rejects the HTML.
    A tappable link keeps its address: 'Open SEC filing: https://...'."""
    s = re.sub(r'<a href="([^"]*)">(.*?)</a>', r"\2: \1", str(text))
    s = re.sub(r"<[^>]+>", "", s)
    return (s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"')
             .replace("&amp;", "&"))


def _send_once(text, plain=False):
    """
    One sendMessage call. Returns (ok, retryable, wait_seconds, detail).
    retryable is False when sending the same message again cannot help.
    """
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text[:4000],
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "disable_notification": False,   # everything buzzes, by choice
    }
    if plain:
        del payload["parse_mode"]
    try:
        r = session.post(url, json=payload, timeout=20)
    except requests.RequestException as e:
        # Deliberate, reviewed 18 Nov 2026: a read timeout is retried even
        # though Telegram may have posted the message and only answered
        # slowly. It cannot be told apart from a message that never arrived,
        # and Telegram has no way to say "send once". A rare duplicate is the
        # better failure for an alert bot than a lost alert.
        return False, True, 0, f"network error ({type(e).__name__})"
    if r.status_code == 200:
        return True, False, 0, ""
    detail = f"HTTP {r.status_code}: {r.text[:200]}"
    if r.status_code == 429:
        try:
            pause = float(r.json().get("parameters", {}).get("retry_after", 5))
        except (ValueError, TypeError, AttributeError):
            pause = 5
        return False, True, pause, detail
    if r.status_code >= 500:
        return False, True, 0, detail
    return False, False, 0, detail


def _deliver(text, quiet=False):
    """Try to send, with retries. True only if Telegram accepted it.
    quiet=True (a private message) logs nothing: in the public log even a
    failed attempt would show that a private message was being sent."""
    global _telegram_down
    if _telegram_down:
        return False
    wait = 2.0
    for attempt in range(1, TELEGRAM_TRIES + 1):
        ok, retryable, pause, detail = _send_once(text)
        if ok:
            return True
        if not quiet:
            log(f"  telegram attempt {attempt}/{TELEGRAM_TRIES} failed: {detail}")
        if not retryable:
            # Telegram refused this message. If the reason is HTML it cannot
            # parse, the plain text is worth more than nothing at all.
            if "HTTP 400" in detail and "parse" in detail.lower():
                if _send_once(_plain(text), plain=True)[0]:
                    if not quiet:
                        log("  sent as plain text instead")
                    return True
            # Wrong token, bot removed from the channel, and so on. Every
            # other message in this run would fail the same way. Not set by
            # a private message (review 4, 16 Dec 2026): the next public
            # send would then log differently and point at it.
            if not quiet:
                _telegram_down = True
            return False
        if attempt < TELEGRAM_TRIES:
            time.sleep(min(pause or wait, 30))
            wait *= 2
    if not quiet:
        _telegram_down = True
    return False


def _outbox_add(text):
    path = outbox_path()
    box = load_json(path, [])
    if not isinstance(box, list):
        box = []
    box.append({"text": text,
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    if len(box) > OUTBOX_MAX:
        log(f"  outbox full, dropping the oldest {len(box) - OUTBOX_MAX}")
        box = box[-OUTBOX_MAX:]
    save_json(path, box)
    log(f"  message saved to {path.name} for the next run ({len(box)} waiting)")


def flush_outbox():
    """
    Send whatever an earlier run could not deliver. Called at the start of
    every module's normal run. Returns how many went out.
    """
    path = outbox_path()
    box = load_json(path, [])
    if not isinstance(box, list) or not box:
        return 0
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return 0
    now = datetime.now(timezone.utc)
    keep, sent = [], 0
    for item in box:
        try:
            first = datetime.fromisoformat(item["at"])
            text = item["text"]
        except (KeyError, TypeError, ValueError):
            continue                       # unreadable entry, drop it
        if (now - first).total_seconds() > OUTBOX_MAX_AGE_H * 3600:
            log(f"  outbox: dropping a message first tried {item['at']}, "
                f"older than {OUTBOX_MAX_AGE_H}h")
            continue
        note = first.astimezone(SGT).strftime("%d %b %H:%M").lstrip("0")
        if _deliver(f"{text}\n<i>Delayed delivery. First tried {note} SGT.</i>"):
            sent += 1
            time.sleep(0.35)
        else:
            keep.append(item)
    if keep:
        save_json(path, keep)
    else:
        path.unlink(missing_ok=True)
    log(f"outbox: {sent} delayed message(s) sent, {len(keep)} still waiting")
    return sent


def telegram(text, silent=True, outbox=True):
    """
    Single choke point for every outbound message.

    SOURCE_TAG and the chat-list header are added here so no formatter needs
    to know about them. `silent` is accepted for older callers and ignored:
    everything buzzes, by Kiian's choice (16 Sep 2026).

    Returns True if the message was delivered, or was saved to the outbox
    for a later run. False means it is lost: Telegram is not configured, or
    this is the read-only heartbeat run, which has no outbox.

    outbox=False (16 Dec 2026): never park this message in the outbox file.
    State is committed to a public repo, and an earnings result names a
    stock from the private MY_TICKERS list. The caller gets False on a
    failure and tries again on its next run instead.
    """
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        if not outbox:
            # A private message (it names a MY_TICKERS stock) is never
            # printed, and nothing is logged: an unlisted name leaves no
            # line either. The Actions log is public. Review, 16 Dec 2026.
            return False
        log("  telegram not configured, printing instead")
        print(text)
        return False
    text = with_preview_head(f"{SOURCE_TAG} {text}")
    if _deliver(text, quiet=not outbox):
        time.sleep(0.35)
        return True
    if OUTBOX_ENABLED and outbox:
        _outbox_add(text)
        return True
    return False


def telegram_check():
    """
    Ask Telegram whether the bot token works and the bot can still see the
    channel. Sends nothing to the channel. Returns (ok, detail).

    Used by the heartbeat. A revoked token or a bot removed from SCOUT used
    to be invisible: every send failed quietly and every run stayed green.
    """
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        return False, "TELEGRAM_TOKEN or TELEGRAM_CHAT_ID is not set"
    base = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}"
    detail = "no answer"
    for attempt in range(1, 4):
        try:
            r = session.get(f"{base}/getChat",
                            params={"chat_id": TELEGRAM_CHAT_ID}, timeout=20)
        except requests.RequestException as e:
            detail = f"network error ({type(e).__name__})"
        else:
            if r.status_code == 200:
                return True, "ok"
            detail = f"HTTP {r.status_code}: {r.text[:120]}"
            if r.status_code in (400, 401, 403, 404):
                return False, detail       # a real refusal, not a blip
        if attempt < 3:
            time.sleep(5 * attempt)
    return False, detail


def send_alert(kind, ticker, company, headline, value, lag, link, message,
               priority="HIGH"):
    """
    Everything is logged to the CSV. Only alerts at or above
    ALERT_MIN_PRIORITY are pushed to Telegram. An alert that goes out only
    because its stock is on MY_TICKERS is logged here at LOW and sent with
    push_private() (16 Dec 2026).
    """
    global alerts_sent
    append_csv(ALERTS_CSV, [
        datetime.now(timezone.utc).isoformat(timespec="seconds"),
        kind, ticker, company, headline,
        int(value) if value else "", lag, link, priority,
    ])

    if PRIORITY_RANK.get(priority, 1) < PRIORITY_RANK[ALERT_MIN_PRIORITY]:
        return False

    if not telegram(message, silent=(priority != "HIGH")):
        return False
    alerts_sent += 1
    return True


# ---------------------------------------------------------------
# XML helpers, namespace agnostic
# ---------------------------------------------------------------

def local(tag):
    return tag.split("}")[-1]


def find_all(root, name):
    return [el for el in root.iter() if local(el.tag) == name]


def find_one(root, name):
    for el in root.iter():
        if local(el.tag) == name:
            return el
    return None


def val(root, name):
    """Text of the first descendant with this name, unwrapping <value>."""
    el = find_one(root, name)
    if el is None:
        return ""
    for child in el:
        if local(child.tag) == "value":
            return (child.text or "").strip()
    return (el.text or "").strip()


def is_true(v):
    return str(v).strip().lower() in ("1", "true", "y")


# ---------------------------------------------------------------
# Stage 1: discovery
# ---------------------------------------------------------------

def feed_url(query, start=0, count=None):
    """
    One page of EDGAR's "latest filings" feed for a form type.

    `query` is used as given. browse-edgar does not decode %20 in the type
    parameter, so a form name containing a space silently returns an empty
    feed rather than an error. It wants a literal '+', which is why
    FEED_QUERIES already spells its entries that way ("SCHEDULE+13").
    """
    url = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent"
           f"&type={query}&company=&dateb=&owner=include")
    if start:
        url += f"&start={start}"
    return url + f"&count={count or FEED_COUNT}&output=atom"


def daily_index_entries(form, days_back=2):
    """
    Diagnostics only (python monitor.py feeds): EDGAR's daily index.

    getcurrent does not serve every form type, but the daily index lists
    every filing EDGAR received, one line per filing, fixed width:

        SC 13G   GoPro, Inc.   1500435   2026-08-20   edgar/data/...

    Slower to appear than the live feed, but complete and reliable.
    """
    out = []
    today = datetime.now(timezone.utc).date()
    for back in range(days_back + 1):
        day = today - timedelta(days=back)
        if day.weekday() >= 5:
            continue
        qtr = (day.month - 1) // 3 + 1
        url = (f"https://www.sec.gov/Archives/edgar/daily-index/{day.year}"
               f"/QTR{qtr}/form.{day.strftime('%Y%m%d')}.idx")
        text = fetch(url)
        if not text:
            continue

        for line in text.splitlines():
            if not line.startswith(form):
                continue
            # Split on runs of 2+ spaces to survive the fixed-width layout.
            parts = re.split(r"\s{2,}", line.strip())
            if len(parts) < 5:
                continue
            ftype, company, cik, filed, path = parts[0], parts[1], parts[2], parts[3], parts[-1]
            if ftype.strip() != form:
                continue
            am = re.search(r"(\d{10}-\d{2}-\d{6})", path)
            if not am:
                continue
            accession = am.group(1)
            cik_clean = re.sub(r"\D", "", cik)
            link = (f"https://www.sec.gov/Archives/edgar/data/{cik_clean}/"
                    f"{accession.replace('-', '')}/{accession}-index.htm")
            out.append({
                "accession": accession, "company": company.strip(),
                "cik": cik_clean, "link": link, "filed": filed.strip(),
            })
    return out


def discover(seen):
    queue = load_json(QUEUE_FILE, [])
    known = {item["key"] for item in queue}
    health = load_json(HEALTH_FILE, {})
    added = 0

    for query, produces in FEED_QUERIES:
        page = 0
        while page < FEED_MAX_PAGES:
            if over_budget():
                log(f"  out of time, skipping {query}; the next run reads it")
                break
            text = fetch(feed_url(query, start=page * FEED_COUNT))
            if not text:
                log(f"  feed unreachable: {query}" + (f" page {page + 1}" if page else ""))
                break

            try:
                entries = find_all(ET.fromstring(text), "entry")
            except ET.ParseError as e:
                log(f"  feed unparseable: {query} :: {e}")
                break

            if not entries and page == 0 and query != "4":
                # Proven fallback: the untyped feed carries every form type.
                log(f"  feed empty for {query}, trying untyped feed")
                alt = fetch(UNTYPED_FEED)
                if alt:
                    try:
                        entries = find_all(ET.fromstring(alt), "entry")
                    except ET.ParseError:
                        entries = []

            if not entries:
                if page == 0:
                    log(f"  feed empty: {query}")
                break

            # The query returned data, so every form it can produce is
            # healthy, even if none of that specific type was filed today.
            stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
            for f in produces:
                health[f] = stamp

            matched = new_here = 0
            for entry in entries:
                link_el = find_one(entry, "link")
                link = link_el.get("href", "") if link_el is not None else ""
                # Only ever follow a link to the SEC itself. Every request
                # this module makes carries SEC_USER_AGENT, a real name and
                # email, and should go nowhere else.
                if not link.startswith("https://www.sec.gov/"):
                    continue
                am = re.search(r"(\d{10}-\d{2}-\d{6})", link)
                if not am:
                    continue
                accession = am.group(1)

                title_el = find_one(entry, "title")
                title = (title_el.text or "") if title_el is not None else ""

                # Title looks like: "SCHEDULE 13G/A - GoPro, Inc. (...) (Subject)"
                form, actual = title_to_form(title, produces)
                if form is None:
                    continue
                matched += 1

                key = f"{form}|{accession}"
                if key in seen or key in known:
                    continue

                upd = find_one(entry, "updated")
                filed = (upd.text or "")[:10] if upd is not None else \
                    datetime.now(timezone.utc).strftime("%Y-%m-%d")

                rest = title.split(" - ", 1)[1] if " - " in title else title
                cm = re.match(r"^(.*?)\s*\((\d{10})\)", rest)
                company = cm.group(1).strip() if cm else rest.strip()
                cik = cm.group(2) if cm else ""

                queue.append({
                    "key": key, "form": form, "accession": accession,
                    "company": company, "cik": cik, "link": link,
                    "filed": filed, "actual_form": actual,
                })
                known.add(key)
                added += 1
                new_here += 1

            # Read another page only when this one was full and every filing
            # on it was new, which means older unseen filings may have
            # scrolled off the end. Meeting one known filing, or a page that
            # adds nothing (EDGAR ignoring `start`), ends the loop.
            if len(entries) < FEED_COUNT or new_here == 0 or new_here < matched:
                break
            page += 1
            log(f"  {query}: page {page} was all new, reading page {page + 1}")

    # A runaway queue means something upstream broke. Cap it and say so.
    if len(queue) > 2000:
        log(f"WARNING: queue at {len(queue)}, trimming to newest 2000")
        queue = queue[-2000:]

    save_json(QUEUE_FILE, queue)
    save_json(HEALTH_FILE, health)
    log(f"discovery: {added} new filings, queue now {len(queue)}")
    return queue


# ---------------------------------------------------------------
# Filing access
# ---------------------------------------------------------------

def filing_html(link):
    """The filing's index page. Raises FetchFailed if it cannot be read."""
    text = fetch(link)
    if text is None:
        raise FetchFailed(f"filing page unavailable: {link}")
    return text


def folder_of(link):
    return link[:link.rfind("/")]


def primary_xml(link, form_type):
    """
    The filing's main XML document, parsed. Returns None when the filing
    has no usable XML. Raises FetchFailed when a download failed, so the
    caller can try the filing again later instead of dropping it.
    """
    folder = folder_of(link)
    text = fetch(f"{folder}/index.json")
    if text is None:
        raise FetchFailed(f"index.json unavailable: {folder}")
    try:
        items = json.loads(text)["directory"]["item"]
    except (ValueError, KeyError, TypeError):
        return None

    xmls = [it for it in items
            if it["name"].lower().endswith(".xml")
            and not re.search(r"-index|^R\d|FilingSummary", it["name"], re.I)]

    xmls.sort(key=lambda it: (0 if it.get("type") == form_type else 1,
                              0 if "primary_doc" in it["name"].lower() else 1))

    failed = 0
    for it in xmls[:3]:
        body = fetch(f"{folder}/{it['name']}")
        if not body:
            failed += 1
            continue
        try:
            return ET.fromstring(body)
        except ET.ParseError:
            continue
    if failed:
        raise FetchFailed(f"filing XML unavailable: {folder}")
    return None


# ---------------------------------------------------------------
# Market cap, optional
# ---------------------------------------------------------------

_cap_cache = {}


def market_cap(ticker):
    if not FINNHUB_KEY or not ticker:
        return None
    if ticker in _cap_cache:
        return _cap_cache[ticker]
    # The key goes in a header, never in the URL: fetch() logs the URL when a
    # request fails, and this repo's logs are public.
    url = ("https://finnhub.io/api/v1/stock/profile2?symbol="
           + requests.utils.quote(ticker, safe=""))
    text = fetch(url, is_sec=False,
                 extra_headers={"X-Finnhub-Token": FINNHUB_KEY})
    if not text:
        return None
    try:
        cap = float(json.loads(text).get("marketCapitalization") or 0) * 1e6
    except (ValueError, TypeError):
        return None
    if cap <= 0:
        return None
    _cap_cache[ticker] = cap
    return cap


# ---------------------------------------------------------------
# Form 4
# ---------------------------------------------------------------

# Filers write these when an issuer has no listed stock. They are not
# tickers. Treating "NONE" as real let unrelated private funds cluster with
# each other, because cluster detection groups buys by ticker.
JUNK_TICKERS = {"NONE", "N/A", "NA", "N.A", "NULL", "-", "--", "0", "TBD", ""}


def clean_ticker(t):
    """
    One usable ticker, or "" if the filing gave none.

    Issuers with two share classes write both in the one field, e.g.
    "HEI, HEI.A" or "LEN, LEN.B". Kept whole, that string is its own
    "ticker", so those buys never clustered with buys filed under plain
    "HEI" and the alert showed both. The first one listed is the main class.

    Also seen in real filings and handled here: "NYSE:FLG" (exchange
    prefix), "[NONE]" and "N.A." (junk with decoration).
    """
    t = (t or "").strip().upper().strip("[](){}\"' ")
    if t in JUNK_TICKERS:
        return ""
    if ":" in t:
        t = t.split(":", 1)[1].strip()
    # "/" is not a separator: BRK/B and BF/B are single tickers.
    first = re.split(r"[,;\s]+", t)[0].strip().rstrip(".")
    return "" if first in JUNK_TICKERS else first


SEC_COMPANIES_FILE = STATE_DIR / "sec_companies.json"
SEC_COMPANIES_URL = "https://www.sec.gov/files/company_tickers.json"
_sec_rows = None
_cik_index = None
_name_index = None


def load_sec_companies(refresh=True):
    """
    The SEC's own list of every exchange-listed company: CIK, ticker, name.

    Used two ways. Form 144 XML has no ticker field, so ticker_for_cik
    resolves it from the issuer CIK; without that every notice arrived blank
    and was demoted to LOW, so the feature had never fired. Trump filings have
    no tickers either, only names, so name_to_ticker resolves those.

    Only monitor.py refreshes this file. trump.py calls it with
    refresh=False and reads the committed copy. Two workflows writing one
    file would collide on git rebase.
    """
    global _sec_rows
    if _sec_rows is not None:
        return _sec_rows

    cached = load_json(SEC_COMPANIES_FILE, [])
    # mark=False: the weekly clock restarts only after a download that
    # worked. It used to restart before the download, so one SEC hiccup
    # meant the list went another full week without a refresh.
    want = refresh and (not cached
                        or due("sec_companies", 7 * 24 * 60, mark=False))
    if want:
        text = fetch(SEC_COMPANIES_URL)
        fresh = []
        if text:
            try:
                for row in json.loads(text).values():
                    fresh.append([str(int(row.get("cik_str"))),
                                  str(row.get("ticker", "")).upper(),
                                  str(row.get("title", ""))])
            except (ValueError, TypeError, AttributeError) as e:
                record_error("sec_companies", f"parse failed: {e}")
        if fresh:
            save_json(SEC_COMPANIES_FILE, fresh)
            mark_done("sec_companies")
            clear_error("sec_companies")
            cached = fresh
        elif not cached:
            record_error("sec_companies", "download failed, no cache")
    _sec_rows = cached or []
    return _sec_rows


def ticker_for_cik(cik, refresh=True):
    global _cik_index
    try:
        key = str(int(str(cik).strip()))
    except (TypeError, ValueError):
        return ""
    if _cik_index is None:
        idx = {}
        for c, t, _ in load_sec_companies(refresh):
            idx.setdefault(c, t)          # first entry is the primary listing
        _cik_index = idx
    return clean_ticker(_cik_index.get(key, ""))


_NAME_DROP = {"INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY",
              "LTD", "LIMITED", "PLC", "HLDGS", "HLDG", "HOLDINGS", "HOLDING",
              "GROUP", "GRP", "THE", "NEW", "DEL", "CL", "CLASS", "A", "B",
              "COMMON", "STOCK", "SHS", "LLC", "LP", "NV", "SA", "AG", "SE"}


def norm_company(name):
    """Reduce a company name to a comparable core: 'Booking Holdings Inc.'
    and 'BOOKING HLDGS INC' both become 'BOOKING'."""
    s = str(name or "").upper().replace("&", " AND ")
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    words = [w for w in s.split() if w not in _NAME_DROP]
    return " ".join(words)


def name_to_ticker(name, refresh=False):
    """
    Exact match on the normalised name only. No prefix or fuzzy matching:
    'BROWN' must never be guessed as Brown-Forman. A wrong ticker is worse
    than showing the company name.
    """
    global _name_index
    if _name_index is None:
        idx, clash = {}, set()
        for c, t, title in load_sec_companies(refresh):
            k = norm_company(title)
            if not k:
                continue
            if k in idx:
                # Same company, second share class (GOOGL and GOOG): keep the
                # first, it is the primary listing. Two DIFFERENT companies
                # sharing a core name is ambiguous, so drop it entirely.
                if idx[k][0] != c:
                    clash.add(k)
                continue
            idx[k] = (c, t)
        _name_index = {k: v[1] for k, v in idx.items() if k not in clash}
    return clean_ticker(_name_index.get(norm_company(name), ""))


# ---------------------------------------------------------------
# Index member lists (16 Dec 2026), see "Names that matter" above
# ---------------------------------------------------------------

def _cell_text(cell):
    return html_unescape(re.sub(r"<[^>]+>", "", cell)).strip()


def parse_sp500(page):
    """Symbols from the constituents table of Wikipedia's S&P 500 list.
    The column is found by its heading, so a reordered table still reads.
    Returns [] if the table is not there."""
    m = re.search(r'<table[^>]*id="constituents"[^>]*>(.*?)</table>',
                  str(page or ""), re.S)
    if not m:
        return []
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S)
    if not rows:
        return []
    head = [_cell_text(c) for c in re.findall(r"<th[^>]*>(.*?)</th>", rows[0], re.S)]
    col = head.index("Symbol") if "Symbol" in head else 0
    out = []
    for row in rows[1:]:
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(cells) > col:
            sym = _cell_text(cells[col]).upper()
            if re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,9}", sym):
                out.append(sym)
    return out


def parse_ndx(obj):
    """Symbols from Nasdaq's Nasdaq-100 list (JSON). [] if not that shape."""
    try:
        rows = obj["data"]["data"]["rows"]
        return [str(r["symbol"]).strip().upper() for r in rows
                if str(r.get("symbol") or "").strip()]
    except (KeyError, TypeError, AttributeError):
        return []


def fetch_sp500():
    """Today's S&P 500 symbols, or None if the page could not be read."""
    try:
        r = session.get(SP500_URL, timeout=30,
                        headers={"User-Agent": LIST_USER_AGENT})
    except requests.RequestException as e:
        log(f"index list: S&P 500 page unreachable ({type(e).__name__})")
        return None
    if r.status_code != 200:
        log(f"index list: S&P 500 page HTTP {r.status_code}")
        return None
    return parse_sp500(r.text)


def fetch_ndx():
    """Today's Nasdaq-100 symbols, or None if Nasdaq could not be read."""
    try:
        r = session.get(NDX_URL, timeout=30, headers=BROWSER_HEADERS)
    except requests.RequestException as e:
        log(f"index list: Nasdaq-100 list unreachable ({type(e).__name__})")
        return None
    if r.status_code != 200:
        log(f"index list: Nasdaq-100 list HTTP {r.status_code}")
        return None
    try:
        return parse_ndx(r.json())
    except ValueError:
        log("index list: Nasdaq-100 list was not JSON")
        return None


def index_lists():
    """{'sp500': [...], 'ndx': [...]}: the saved lists, or the seed copies
    in names_seed.py for any list the file does not hold."""
    st = load_json(INDEX_FILE, {})
    st = st if isinstance(st, dict) else {}
    out = {}
    for key, seed in (("sp500", SP500_SEED), ("ndx", NDX_SEED)):
        got = st.get(key)
        ok = isinstance(got, list) and all(isinstance(x, str) for x in got) and got
        out[key] = list(got) if ok else list(seed)
    return out


def refresh_index_members():
    """
    Read both index lists again, once every INDEX_REFRESH_DAYS. Each list
    is replaced only by a fresh copy of plausible size; a failed or short
    read keeps the last good list (the seed before the first refresh) and
    is recorded, so the heartbeat reports it after three failures in a row.
    After a failure it tries again in INDEX_RETRY_HOURS, not every run.
    Returns True when both lists were refreshed.
    """
    if not due("index_members", INDEX_REFRESH_DAYS * 24 * 60, mark=False):
        return False
    if not due("index_members_try", INDEX_RETRY_HOURS * 60):
        return False
    lists = index_lists()
    fresh, problems = dict(lists), []
    for key, fetcher, minimum in (("sp500", fetch_sp500, SP500_MIN),
                                  ("ndx", fetch_ndx, NDX_MIN)):
        try:
            got = fetcher()
        except Exception as e:                 # never take the run down
            got = None
            log(f"index list: {key} failed ({type(e).__name__})")
        if not got:
            problems.append(f"{key} unreadable")
        elif len(got) < minimum:
            problems.append(f"{key} only {len(got)} rows")
        else:
            fresh[key] = got
    if fresh != lists:
        fresh["updated"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        save_json(INDEX_FILE, fresh)
        log(f"index list: S&P 500 {len(fresh['sp500'])}, "
            f"Nasdaq-100 {len(fresh['ndx'])}")
    if problems:
        record_error("index_members", "; ".join(problems))
        return False
    mark_done("index_members")
    clear_error("index_members")
    return True


def public_names():
    """ticker_key() of every name that matters except MY_TICKERS."""
    lists = index_lists()
    return {ticker_key(t) for t in
            lists["sp500"] + lists["ndx"] + list(FOREIGN_NAMES)} - {""}


def name_reach(ticker, names=None):
    """'public' if the stock is on a public list, 'private' if only on
    MY_TICKERS, '' if it is a name nobody follows."""
    key = ticker_key(ticker)
    if not key:
        return ""
    if key in (public_names() if names is None else names):
        return "public"
    return "private" if key in MY_TICKERS else ""


# ---------------------------------------------------------------
# Why it matters (16 Dec 2026)
# ---------------------------------------------------------------
#
# Kiian asked for one short line on insider buy alerts saying why the buy
# matters, only when there is something to say. Up to two reasons, one line:
#   First insider buy here in N months     no other buy of the stock in buys.csv
#   Biggest insider buy here in N months   bigger than every other one there
#   Stock 34% below its 52-week high       from Nasdaq's quote summary
# N is the history buys.csv really holds, up to WHY_LOOKBACK_DAYS: the file
# keeps 180 days but only started on 28 Aug 2026, so nothing claims "6
# months" before it has them, and nothing is claimed with under
# WHY_MIN_MONTHS of history.
#
# The 52-week figures come from Nasdaq, not Yahoo. On 16 Dec 2026 Yahoo's
# chart endpoint answered plain requests (and curl) with HTTP 429 "Edge: Too
# Many Requests"; only a browser imitation (curl_cffi, which yfinance uses)
# got through. The filings monitor runs every 5 minutes and should not
# depend on that. Nasdaq's quote summary answers a plain request and is the
# host earnings.py already reads from GitHub.
WHY_LOOKBACK_DAYS = 180       # buys.csv is pruned to 180 days
WHY_MIN_MONTHS = 2            # less history than this: say nothing about firsts
WHY_DRAWDOWN_PCT = 30         # "Stock 34% below its 52-week high" at 30% or more
QUOTE_URL = "https://api.nasdaq.com/api/quote/{symbol}/summary?assetclass=stocks"


def _price(text):
    try:
        return float(str(text).replace("$", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def parse_quote(obj):
    """(previous close, 52-week high) from Nasdaq's quote summary, or None."""
    try:
        s = obj["data"]["summaryData"]
        close = _price(s["PreviousClose"]["value"])
        high = _price(str(s["FiftTwoWeekHighLow"]["value"]).split("/")[0])
    except (KeyError, TypeError, AttributeError):
        return None
    if not close or not high or close <= 0 or high <= 0:
        return None
    return close, high


def fetch_quote(ticker, quiet=False):
    """
    (previous close, 52-week high) for a ticker, or None. Never logs the
    ticker: an alert can be for a stock on the private MY_TICKERS list and
    the Actions logs of this repo are public. quiet=True (a MY_TICKERS
    alert) logs nothing at all, so no line ties the run to a private send.
    """
    symbol = re.sub(r"[/\-]", ".", clean_ticker(ticker))
    if not symbol:
        return None
    url = QUOTE_URL.format(symbol=requests.utils.quote(symbol, safe="."))
    try:
        r = session.get(url, timeout=20, headers=BROWSER_HEADERS)
        if r.status_code != 200:
            if not quiet:
                log(f"why line: quote HTTP {r.status_code}")
            return None
        return parse_quote(r.json())
    except (requests.RequestException, ValueError) as e:
        if not quiet:
            log(f"why line: quote unavailable ({type(e).__name__})")
        return None


def _when(row, *keys):
    for key in keys:
        try:
            d = datetime.fromisoformat(str(row.get(key) or "")[:25])
        except ValueError:
            continue
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    return None


def buy_history_reason(ticker, accession, value):
    """'First insider buy here in N months', 'Biggest ...', or ''."""
    if not ticker or not BUYS_CSV.exists():
        return ""
    with BUYS_CSV.open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    logged = [d for d in (_when(r, "timestamp") for r in rows) if d]
    if not logged:
        return ""
    now = datetime.now(timezone.utc)
    covered = min(WHY_LOOKBACK_DAYS, (now - min(logged)).days)
    months = covered // 30
    if months < WHY_MIN_MONTHS:
        return ""
    cutoff = now - timedelta(days=months * 30)
    key = ticker_key(ticker)
    others = []
    for r in rows:
        if ticker_key(clean_ticker(r.get("ticker"))) != key:
            continue
        if r.get("accession") == accession:
            continue                           # this filing itself
        d = _when(r, "trade_date", "timestamp")
        if d is None or d < cutoff:
            continue
        try:
            others.append(float(r.get("value_usd") or 0))
        except ValueError:
            others.append(0.0)
    if not others:
        return f"First insider buy here in {months} months"
    if value > max(others):
        return f"Biggest insider buy here in {months} months"
    return ""


def drawdown_reason(ticker, quiet=False):
    """'Stock 34% below its 52-week high' at WHY_DRAWDOWN_PCT or more."""
    q = fetch_quote(ticker, quiet=quiet)
    if not q:
        return ""
    close, high = q
    pct = (1 - close / high) * 100
    # int(), not round(): the number shown is never under the threshold.
    return f"Stock {int(pct)}% below its 52-week high" if pct >= WHY_DRAWDOWN_PCT else ""


def why_it_matters(ticker, accession, value, quiet=False):
    """One short line, or '' when there is nothing to say."""
    parts = [p for p in (buy_history_reason(ticker, accession, value),
                         drawdown_reason(ticker, quiet=quiet)) if p]
    return ". ".join(parts) + "." if parts else ""


CLUSTER_STATE_FILE = STATE_DIR / "cluster_alerts.json"


def cluster_should_alert(ticker, insiders):
    """
    True if this cluster is new, or has grown enough to be worth a second
    alert. Records the alert when it returns True. Public names only: a
    MY_TICKERS cluster uses private_cluster_due() and stores nothing.
    """
    st = load_json(CLUSTER_STATE_FILE, {})
    now = datetime.now(timezone.utc)
    prev = st.get(ticker)
    if prev:
        try:
            age_days = (now - datetime.fromisoformat(prev["at"])).total_seconds() / 86400
        except (KeyError, ValueError):
            age_days = 999
        if age_days < CLUSTER_COOLDOWN_DAYS:
            # Inside the cooldown, the only thing that breaks the silence is
            # the cluster crossing the milestone for the first time.
            crossed = (int(prev.get("insiders", 0)) < CLUSTER_BIG_MILESTONE
                       <= insiders)
            if not crossed:
                return False
    st[ticker] = {"at": now.isoformat(timespec="seconds"), "insiders": insiders}
    # Drop entries far outside the window so the file stays small.
    keep = {}
    for k, v in st.items():
        try:
            if (now - datetime.fromisoformat(v["at"])).days < CLUSTER_COOLDOWN_DAYS * 4:
                keep[k] = v
        except (KeyError, ValueError, TypeError):
            pass
    save_json(CLUSTER_STATE_FILE, keep)
    return True


def private_cluster_due(ticker, insiders, accession, trade_date):
    """
    The cluster cooldown for a stock that is on MY_TICKERS only, worked out
    from public files instead of stored (review 2, 16 Dec 2026: a sealed
    copy re-sealed every run grew the repo by about 225 MB a year). Call it
    before this buy's own LOW row is written. Mirrors cluster_should_alert:

    - Every cluster buy leaves an INSIDER_CLUSTER row in alerts.csv, the
      silenced ones too. Replayed over the whole file, a row is an alert
      when no earlier alert falls in the CLUSTER_COOLDOWN_DAYS before it
      (review 3). Due when the last alert is that old.
    - Inside the cooldown, due once when the cluster reaches
      CLUSTER_BIG_MILESTONE insiders: the count at the last alert was
      under it and no later row reached it. Counts are rebuilt from
      buys.csv as cluster_check made them, each row's window running from
      its own trade date (review 4).

    A failure here returns False quietly: it must never cost the filing its
    public LOW row or add a log line an unlisted name would not have.
    """
    try:
        return _private_cluster_due(ticker, insiders)
    except Exception:
        return False


def _private_cluster_due(ticker, insiders):
    now = datetime.now(timezone.utc)
    cooldown = timedelta(days=CLUSTER_COOLDOWN_DAYS)
    key = ticker_key(ticker)
    rows = []                                   # (logged, accession)
    if ALERTS_CSV.exists():
        with ALERTS_CSV.open(newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r.get("type") != "INSIDER_CLUSTER" or ticker_key(r.get("ticker")) != key:
                    continue
                d = _when(r, "timestamp")
                acc = re.search(r"(\d{10}-\d{2}-\d{6})", r.get("link") or "")
                if d:
                    rows.append((d, acc.group(1) if acc else ""))
    rows.sort()
    last = None
    for i, (d, _) in enumerate(rows):
        if last is None or d - rows[last][0] >= cooldown:
            last = i
    if last is None or now - rows[last][0] >= cooldown:
        return True
    if insiders < CLUSTER_BIG_MILESTONE:
        return False

    # In file order: both files are append-only, and several filings of one
    # cluster are often handled within the same second, so the order of the
    # rows, not their timestamps, says which buys came first.
    buys = []                                   # (logged, trade date, insider)
    where = {}                                  # accession -> its position
    if BUYS_CSV.exists():
        with BUYS_CSV.open(newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if clean_ticker(r.get("ticker")) != ticker:
                    continue
                try:
                    td = datetime.strptime(str(r.get("trade_date"))[:10], "%Y-%m-%d").date()
                except ValueError:
                    continue
                where[r.get("accession", "")] = len(buys)
                buys.append((_when(r, "timestamp"), td, r.get("insider", "")))

    def count_at(logged, acc):
        """Insiders cluster_check counted when this row was written: the
        buys up to this filing's own, within the window of its trade date.
        By time only if the filing's buy row was pruned."""
        if acc in where:
            seen = buys[:where[acc] + 1]
            td = buys[where[acc]][1]
        else:
            seen = [b for b in buys if b[0] and b[0] <= logged]
            td = logged.date()
        cutoff = td - timedelta(days=CLUSTER_WINDOW_DAYS)
        return len({b[2] for b in seen if b[1] >= cutoff})

    if count_at(*rows[last]) >= CLUSTER_BIG_MILESTONE:
        return False
    return not any(count_at(*rows[j]) >= CLUSTER_BIG_MILESTONE
                   for j in range(last + 1, len(rows)))


def push_private(text, priority):
    """
    Send an alert that reaches the phone only because its stock is on
    MY_TICKERS (review, 16 Dec 2026). Nothing public may differ from a name
    nobody follows: no CSV row beyond the LOW one already written, never
    the outbox (a failed send is lost, on purpose), not counted in the run
    total that the public log prints, never printed.
    """
    if PRIORITY_RANK.get(priority, 1) < PRIORITY_RANK[ALERT_MIN_PRIORITY]:
        return False
    return telegram(text, outbox=False)


def cluster_check(ticker, trade_date):
    """Distinct insiders buying the same ticker inside the window."""
    out = {"fires": False, "insiders": 0, "total": 0.0}
    if not ticker or not BUYS_CSV.exists():
        return out
    try:
        cutoff = datetime.strptime(str(trade_date)[:10], "%Y-%m-%d") - \
            timedelta(days=CLUSTER_WINDOW_DAYS)
    except ValueError:
        cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - \
            timedelta(days=CLUSTER_WINDOW_DAYS)

    names, total = set(), 0.0
    with BUYS_CSV.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if clean_ticker(row.get("ticker")) != ticker:
                continue
            try:
                d = datetime.strptime(str(row.get("trade_date"))[:10], "%Y-%m-%d")
            except ValueError:
                continue
            if d < cutoff:
                continue
            names.add(row.get("insider", ""))
            try:
                total += float(row.get("value_usd") or 0)
            except ValueError:
                pass

    out["insiders"] = len(names)
    out["total"] = total
    out["fires"] = len(names) >= CLUSTER_MIN_INSIDERS
    return out


def handle_form4(item):
    root = primary_xml(item["link"], "4")
    if root is None or local(root.tag) != "ownershipDocument":
        return False

    ticker = (clean_ticker(val(root, "issuerTradingSymbol"))
              or ticker_for_cik(val(root, "issuerCik")))
    company = val(root, "issuerName") or item["company"]

    # An amendment corrects an earlier filing. Label it so a changed number
    # never looks like a brand new purchase.
    amended = str(val(root, "documentType")).strip().endswith("/A")

    # A purchase made under a pre-scheduled 10b5-1 plan was decided months
    # ago. It carries far less signal than a discretionary open market buy.
    planned = is_true(val(root, "aff10b5One"))

    owners = []
    for o in find_all(root, "reportingOwner"):
        name = val(o, "rptOwnerName")
        if not name:
            continue
        rel = find_one(o, "reportingOwnerRelationship")
        roles = []
        if rel is not None:
            if is_true(val(rel, "isDirector")):
                roles.append("Director")
            if is_true(val(rel, "isOfficer")):
                roles.append(val(rel, "officerTitle") or "Officer")
            if is_true(val(rel, "isTenPercentOwner")):
                roles.append("10% owner")
        owners.append((name, ", ".join(roles)))

    insider, role = owners[0] if owners else ("Unknown", "")

    shares = value = after = priced = 0.0
    trade_date = ""
    for tx in find_all(root, "nonDerivativeTransaction"):
        if val(tx, "transactionCode") != "P":
            continue
        if val(tx, "transactionAcquiredDisposedCode") != "A":
            continue
        try:
            s = float(val(tx, "transactionShares").replace(",", "") or 0)
            p = float(val(tx, "transactionPricePerShare").replace(",", "") or 0)
            a = float(val(tx, "sharesOwnedFollowingTransaction").replace(",", "") or 0)
        except ValueError:
            continue
        d = val(tx, "transactionDate")
        shares += s
        if p > 0:
            value += s * p
            priced += s
        if a:
            after = a
        if d and (not trade_date or d < trade_date):
            trade_date = d

    if shares <= 0:
        return False

    avg_price = value / priced if priced else 0
    # Holding change. Three cases: the filing did not say what is held after
    # the trade (unknown), nothing was held before (a new position), or a
    # real percentage. Unknown used to be reported as "new position".
    prior = after - shares
    if after <= 0:
        pct = None
    elif prior > 0:
        pct = shares / prior * 100
    else:
        pct = 999
    lag = days_between(trade_date, item["filed"]) if trade_date else ""

    append_csv(BUYS_CSV, [
        datetime.now(timezone.utc).isoformat(timespec="seconds"),
        trade_date, ticker, company, insider, role,
        int(shares), f"{avg_price:.2f}" if avg_price else "",
        int(value),
        "" if pct is None else ("NEW" if pct == 999 else f"{pct:.1f}"),
        item["accession"],
    ])

    cluster = cluster_check(ticker, trade_date)
    notable = is_notable(insider)
    big = value >= BIG_TRADE_OVERRIDE
    passes = (value >= MIN_TRADE_VALUE
              and (pct is None or pct >= MIN_HOLDING_CHANGE_PCT))
    # A pre-scheduled 10b5-1 buy is not a conviction signal, so it must not
    # open a cluster. Nor does a cluster whose combined buying is still
    # under the dollar floor.
    cluster_ok = (cluster["fires"] and not planned
                  and cluster["total"] >= CLUSTER_MIN_TOTAL)

    if not (passes or cluster_ok or notable or big):
        return False

    if FINNHUB_KEY and ticker:
        cap = market_cap(ticker)
        if cap is not None and cap < MIN_MARKET_CAP:
            return False

    # Names that matter (16 Dec 2026, Kiian): a famous filer counts in any
    # company; otherwise the stock must be on a list. A name nobody follows
    # is logged at LOW and does not start a cluster cooldown, so the record
    # stays complete for later review.
    reach = "public" if notable else name_reach(ticker)
    private = reach == "private"
    # Worked out before this buy's own row is written (it reads alerts.csv).
    private_cluster_ok = (private and cluster_ok
                          and private_cluster_due(ticker, cluster["insiders"],
                                                  item["accession"], trade_date))
    if reach != "public":
        # The public record of a MY_TICKERS stock is exactly that of a name
        # nobody follows: a LOW row for every buy, no cluster cooldown in
        # plain text (review, 16 Dec 2026).
        send_alert("INSIDER_CLUSTER" if cluster_ok else "INSIDER_BUY",
                   ticker, company, f"{insider} {money(value)}", value, lag,
                   item["link"], "", "LOW")
        if not reach:
            return False

    # Start the cooldown clock only now, when an alert is really going out.
    # It used to start before the market cap check above, so a cluster that
    # check then dropped still silenced the next seven days.
    if cluster_ok and not (private_cluster_ok if private else
                           cluster_should_alert(ticker, cluster["insiders"])):
        # Already alerted this cluster recently and it has not grown enough.
        # The buy is still logged to buys.csv above.
        cluster_ok = False
        if not (passes or notable or big):
            return False
    cluster["fires"] = cluster_ok

    priority = "HIGH" if cluster["fires"] else ("MEDIUM" if passes else "LOW")
    if big:
        priority = "HIGH"
    if REQUIRE_TICKER and not ticker:
        priority = "LOW"
    if planned:
        priority = "LOW"          # scheduled, not a conviction signal
    if notable:
        priority = "HIGH"         # watchlist always wins

    title = (f"INSIDER CLUSTER - {cluster['insiders']} BUYERS"
             if cluster["fires"] else "INSIDER BUY")
    if notable:
        title = "WATCHLIST BUY"
    if amended:
        title = "AMENDED " + title

    kind = title.replace(f" - {cluster['insiders']} BUYERS", "")
    rows = [
        ("Person", insider),
        ("Role", role),
        ("Shares", f"{num(shares)} at ${avg_price:.2f}" if avg_price
                   else [num(shares), "price not disclosed"]),
        ("Value", money(value) if value else "n/a"),
        ("Holding", "not disclosed" if pct is None
                    else ("new position" if pct == 999 else f"+{pct:.1f}%")),
        ("Traded", dmy(trade_date)),
        ("Filed", dmy(item["filed"]) + (f" (lag {lag}d)" if lag != "" else "")),
    ]
    if cluster["fires"]:
        rows += [None,
                 ("Cluster", f"{cluster['insiders']} insiders in "
                             f"{CLUSTER_WINDOW_DAYS} days"),
                 ("Together", money(cluster["total"]))]
    sub = (f"{company}{DOT}{cluster['insiders']} insiders buying"
           if cluster["fires"] else f"{company}{DOT}open-market buy")
    # Only for alerts that reach the phone: the quote is a web request.
    sends = PRIORITY_RANK.get(priority, 1) >= PRIORITY_RANK[ALERT_MIN_PRIORITY]
    why = (why_it_matters(ticker, item["accession"], value, quiet=private)
           if sends else "")
    text = card(f"{kind}{DOT}{ticker}" if ticker else kind, rows,
                tag=priority_tag(priority, notable), sub=sub, why=why,
                note=("Pre-scheduled 10b5-1 plan: not a conviction signal."
                      if planned else "Bought on the open market with "
                                      "their own money."),
                link=item["link"], link_text="Open SEC filing")

    if private:
        return push_private(text, priority)
    return send_alert(
        "INSIDER_CLUSTER" if cluster["fires"] else "INSIDER_BUY",
        ticker, company, f"{insider} {money(value)}", value, lag,
        item["link"], text, priority)


# ---------------------------------------------------------------
# Form 144
# ---------------------------------------------------------------

def handle_form144(item):
    root = primary_xml(item["link"], "144")
    if root is None:
        return False

    company = val(root, "issuerName") or item["company"]
    # Form 144 XML carries no ticker, so resolve it from the issuer CIK.
    ticker = (clean_ticker(val(root, "issuerTradingSymbol"))
              or ticker_for_cik(val(root, "issuerCik") or val(root, "cik")))
    units = val(root, "unitsToBeSold")
    sale_date = val(root, "approxSaleDate")
    broker = val(root, "brokerName") or val(root, "nameOfBrokerFirm")
    person = (val(root, "personName")
              or val(root, "nameOfPersonForWhoseAccountTheSecuritiesAreToBeSold")
              or val(root, "relationshipToIssuer"))
    try:
        value = float(val(root, "aggregateMarketValue").replace(",", "") or 0)
    except ValueError:
        value = 0

    if not units and not value:
        return False
    # 16 Dec 2026 (Kiian): $100M and up, and only in names that matter (or
    # a famous seller, any company). Logged at LOW otherwise.
    reach = "public" if is_notable(person) else name_reach(ticker)
    priority = "MEDIUM" if value >= FORM144_MIN_VALUE and reach else "LOW"
    if REQUIRE_TICKER and not ticker:
        priority = "LOW"
    private = reach == "private" and priority != "LOW"

    rows = [
        ("Ticker", "" if ticker else "not in filing"),
        ("Person", person),
        ("Shares", num(units) if units else ""),
        ("Value", money(value) if value else ""),
        ("Sale date", dmy(sale_date)),
        ("Broker", broker),
        ("Filed", dmy(item["filed"])),
    ]

    text = card(f"SELL NOTICE{DOT}{ticker}" if ticker else "SELL NOTICE",
                rows, tag=priority,
                sub=f"{company}{DOT}Form 144, proposed sale",
                note="Filed BEFORE the sale happens. Intent to sell, not a "
                     "completed trade.",
                link=item["link"], link_text="Open SEC filing")
    if private:
        # Logged as a name nobody follows, sent privately (review 16 Dec 2026).
        send_alert("FORM_144", ticker, company, f"proposed sale {money(value)}",
                   value, "", item["link"], "", "LOW")
        return push_private(text, priority)
    return send_alert("FORM_144", ticker, company,
                      f"proposed sale {money(value)}", value, "",
                      item["link"], text, priority)


# ---------------------------------------------------------------
# Schedule 13D / 13G
# ---------------------------------------------------------------

PERCENT_RE = re.compile(
    r"(?:percent(?:age)?\s+of\s+class|percent\s+of\s+outstanding)"
    r"[^0-9]{0,120}?(\d{1,2}(?:\.\d{1,2})?)\s*%", re.IGNORECASE | re.DOTALL)
PERCENT_FALLBACK_RE = re.compile(r"\b(\d{1,2}\.\d{1,2})\s*%")


def parse_stake(html):
    """Percent of class from a 13D or 13G. Returns 0 if unreadable."""
    if not html:
        return 0.0
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"&nbsp;?", " ", text)
    text = re.sub(r"\s+", " ", text)

    m = PERCENT_RE.search(text)
    if m:
        try:
            v = float(m.group(1))
            if 0 < v <= 100:
                return v
        except ValueError:
            pass

    # Fall back to the largest plausible percentage in the document.
    vals = []
    for x in PERCENT_FALLBACK_RE.findall(text):
        try:
            v = float(x)
            if 0 < v <= 100:
                vals.append(v)
        except ValueError:
            continue
    return max(vals) if vals else 0.0


def filer_name(html, fallback=""):
    if not html:
        return fallback
    idx = html.find("Filed by")
    if idx > -1:
        tail = html[idx:idx + 1500]
        m = re.search(r'class="companyName">\s*([^<(]{3,120})', tail, re.I)
        if m:
            return m.group(1).replace("&amp;", "&").strip()
    return fallback


def handle_stake(item):
    """
    SC 13D and SC 13G. An investor crossing 5% of a company.

    This is the one filing type in the system where the information is often
    genuinely unnoticed for days. Institutional filers are excluded because
    an index fund crossing 5% is mechanical, not a view.
    """
    html = filing_html(item["link"])      # raises FetchFailed, tried again later
    who = filer_name(html, "")

    # The "Filed by" parser fails on many layouts, so also scan the whole
    # page. A watchlist hit overrides everything below.
    hit = notable_in_text(html)
    notable = bool(hit) or is_notable(who)
    activist = item["form"] == "SC 13D"
    amended = "/A" in str(item.get("actual_form", ""))

    if is_institutional(who) and not notable:
        return False          # routine index and custodian filings
    if STAKES_NOTABLE_ONLY and not notable:
        # Not pushed. A first-time filing by a non-institutional holder is
        # the GoPro case (13G on 20 Aug 2026, +46% eleven days later) that
        # this module was added for, and until 18 Nov 2026 those left no
        # trace at all. They are now written to alerts.csv at LOW, so the
        # watchlist-only rule can be judged against real numbers later.
        # Amendments are skipped: they are most of the volume and routine.
        if not amended:
            send_alert("STAKE_13D" if activist else "STAKE_13G", "",
                       item["company"],
                       f"{who or 'filer not parsed'} (not on watchlist)",
                       0, "", item["link"], "", "LOW")
        return False

    # Open the actual document for the stake size.
    stake = 0.0
    folder = folder_of(item["link"])
    idx = fetch(f"{folder}/index.json")
    if idx:
        try:
            items = json.loads(idx)["directory"]["item"]
            docs = [it["name"] for it in items
                    if re.search(r"\.(htm|html|txt)$", it["name"], re.I)
                    and not re.search(r"-index|^R\d", it["name"], re.I)]
            for name in docs[:2]:
                body = fetch(f"{folder}/{name}")
                stake = parse_stake(body)
                if stake:
                    break
        except (ValueError, KeyError):
            pass

    if stake and stake < STAKE_MIN_PERCENT:
        return False

    priority = "HIGH" if (activist or stake >= 8) else "MEDIUM"
    if amended:
        priority = "MEDIUM"      # updates to an existing stake are routine
    if notable:
        priority = "HIGH"

    rows = [
        ("Filer", who or (hit.title() if hit else "see filing")),
        ("Form", [(item.get("actual_form") or item["form"])]
                 + (["amendment"] if amended else [])),
        ("Stake", f"{stake:.1f}% of class" if stake else "see filing"),
        ("Filed", dmy(item["filed"])),
    ]

    title = ("WATCHLIST STAKE" if notable
             else ("ACTIVIST STAKE" if activist else "NEW 5% STAKE"))

    return send_alert(
        "STAKE_13D" if activist else "STAKE_13G",
        "", item["company"], f"{who} {stake:.1f}%", 0, "", item["link"],
        card(title, rows, tag=priority_tag(priority, notable),
             sub=f"{item['company']}{DOT}"
                 + ("13D, activist" if activist else "13G, passive"),
             # Per form since 24 Dec 2026: the passive note also went out on
             # activist stakes.
             note=("A 13D filer may push the company for changes."
                   if activist else "A 13G filer holds the stake passively, "
                                    "with no plan to push for changes."),
             link=item["link"], link_text="Open SEC filing"),
        priority)


HANDLERS = {
    "4": handle_form4,
    "144": handle_form144,
    "SC 13D": handle_stake,
    "SC 13G": handle_stake,
}


# ---------------------------------------------------------------
# Stage 2: drain
# ---------------------------------------------------------------

def drain(queue, seen):
    processed = 0
    newly_seen = []
    retry, dropped = [], []

    while queue and processed < MAX_FILINGS_PER_RUN and alerts_sent < MAX_ALERTS_PER_RUN:
        if over_budget():
            log(f"  out of time after {processed} filings, "
                f"{len(queue)} left queued for the next run")
            break
        item = queue.pop(0)
        processed += 1
        try:
            handler = HANDLERS.get(item["form"])
            if handler:
                handler(item)
        except FetchFailed as e:
            # The SEC did not serve the filing's documents. That is usually
            # a timeout or a 5xx, so put it back for a later run rather than
            # mark it seen and lose it.
            item["tries"] = int(item.get("tries", 0)) + 1
            if item["tries"] < MAX_FILING_TRIES:
                log(f"  will retry {item['form']} {item['accession']} "
                    f"(try {item['tries']}/{MAX_FILING_TRIES}): {e}")
                retry.append(item)
                continue
            log(f"  giving up on {item['form']} {item['accession']} "
                f"after {item['tries']} tries: {e}")
            dropped.append(item["accession"])
        except Exception as e:
            log(f"  error on {item['form']} {item['accession']}: {e}")
        newly_seen.append(item["key"])

    # Retries go to the back, so one bad filing never blocks the others.
    queue.extend(retry)
    save_json(QUEUE_FILE, queue)

    # One dropped filing is a blip. Dropping them run after run means the
    # SEC changed something, and the heartbeat reports it at three in a row.
    if dropped:
        record_error("filings_unreadable",
                     f"{len(dropped)} dropped after {MAX_FILING_TRIES} tries, "
                     f"e.g. {dropped[0]}")
    elif processed:
        clear_error("filings_unreadable")

    seen.extend(newly_seen)
    if len(seen) > SEEN_MAX:
        seen = seen[-SEEN_MAX:]
    save_json(SEEN_FILE, seen)

    log(f"drain: processed {processed}, alerts {alerts_sent}, "
        f"retrying {len(retry)}, queue left {len(queue)}")


# ---------------------------------------------------------------
# CNN Fear and Greed index
# ---------------------------------------------------------------

FNG_URL = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
FNG_STATE = STATE_DIR / "fear_greed.json"

FNG_LEVELS = ["extreme fear", "fear", "neutral", "greed", "extreme greed"]


def fng_level(score):
    """CNN's own bands, used when the API omits the rating string."""
    s = float(score)
    if s < 25:
        return "extreme fear"
    if s < 45:
        return "fear"
    if s <= 55:
        return "neutral"
    if s <= 75:
        return "greed"
    return "extreme greed"


def fng_label(rating):
    """'extreme fear' -> 'Extreme Fear', as Kiian wrote the levels."""
    return str(rating or "").strip().title()


def fetch_fng():
    try:
        r = session.get(FNG_URL, timeout=25, headers={
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                           "AppleWebKit/537.36 (KHTML, like Gecko) "
                           "Chrome/126.0.0.0 Safari/537.36"),
            "Accept": "application/json, text/plain, */*",
            "Referer": "https://edition.cnn.com/markets/fear-and-greed",
            "Origin": "https://edition.cnn.com",
        })
    except requests.RequestException as e:
        record_error("fear_greed", f"unreachable: {e}")
        return None
    if r.status_code != 200:
        record_error("fear_greed", f"HTTP {r.status_code}")
        return None
    try:
        d = r.json().get("fear_and_greed") or {}
    except ValueError:
        record_error("fear_greed", "non-JSON response")
        return None

    score = d.get("score")
    if score is None:
        record_error("fear_greed", "no score in payload")
        return None

    rating = str(d.get("rating") or fng_level(score)).strip().lower()
    if rating not in FNG_LEVELS:
        rating = fng_level(score)

    return {
        "score": round(float(score), 1),
        "rating": rating,
        "prev_close": d.get("previous_close"),
        "week_ago": d.get("previous_1_week"),
        "month_ago": d.get("previous_1_month"),
    }


def check_fear_greed():
    """Alert only when the LEVEL changes, not on every score wobble."""
    now = fetch_fng()
    if not now:
        return

    prev = load_json(FNG_STATE, {})
    last_rating = prev.get("rating")

    save_json(FNG_STATE, {"rating": now["rating"], "score": now["score"],
                          "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
    clear_error("fear_greed")

    if not last_rating:
        log(f"fear & greed baseline set: {now['rating']} ({now['score']})")
        return
    if last_rating == now["rating"]:
        log(f"fear & greed unchanged: {now['rating']} ({now['score']})")
        return

    # Kiian, 16 Dec 2026: "i only want to know the shift". The message is
    # the title, a blank line and "Extreme Fear -> Fear", nothing else: no
    # score, no history block, no note, no link. Same trigger as before (a
    # change of level). Was a full card with the score, the previous close,
    # week and month, a note and a CNN link.
    telegram(short_message("FEAR & GREED", [
        f"{fng_label(last_rating)} -> {fng_label(now['rating'])}"]))
    log(f"fear & greed: {last_rating} -> {now['rating']}")


# ---------------------------------------------------------------
# Self healing
# ---------------------------------------------------------------

ERROR_FILE = STATE_DIR / "errors.json"
SCHEDULE_FILE = STATE_DIR / "schedule.json"


def stamp(fname, error=None, **extra):
    """
    Record a module's outcome in its own state file.

    Success sets last_ok and clears any error. Failure keeps the previous
    last_ok, so the file still shows when it last genuinely worked, and adds
    last_error plus a consecutive fail_count. The heartbeat reads both.

    Each module writes only its own file. A shared errors file would be
    edited by several workflows at once and collide on git rebase.
    """
    path = STATE_DIR / fname
    st = load_json(path, {})
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if error is None:
        st["last_ok"] = now
        st.pop("last_error", None)
        st.pop("error_at", None)
        st["fail_count"] = 0
    else:
        st["last_error"] = str(error)[:200]
        st["error_at"] = now
        st["fail_count"] = int(st.get("fail_count", 0)) + 1
    st.update(extra)
    save_json(path, st)


def due(job, every_minutes, mark=True):
    """
    True if this job has not run in the last `every_minutes`.

    Replaces the old `datetime.now().minute < 5` gate. GitHub throttles the
    5-minute cron down to one run every 20-40 minutes at random minutes, so a
    run landing in minutes 0-4 of the hour was down to chance. Fear and Greed
    went 11 hours between checks because of it. Tracking the last run time
    makes the interval hold regardless of when the runner starts.

    With mark=False the clock is not restarted here. The caller restarts it
    with mark_done(job) once the job has actually succeeded.
    """
    sched = load_json(SCHEDULE_FILE, {})
    now = datetime.now(timezone.utc)
    last = sched.get(job)
    if last:
        try:
            if (now - datetime.fromisoformat(last)).total_seconds() < every_minutes * 60:
                return False
        except ValueError:
            pass
    if mark:
        sched[job] = now.isoformat(timespec="seconds")
        save_json(SCHEDULE_FILE, sched)
    return True


def mark_done(job):
    sched = load_json(SCHEDULE_FILE, {})
    sched[job] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    save_json(SCHEDULE_FILE, sched)


def digest_already_sent(state, week):
    """
    True if this week's digest has already gone out.

    The two Monday digests are now started by Kick.gs as well as by cron,
    with extra cron times as a backup, so a digest job can run several times
    in one week. `state` is the module's own state file contents and `week`
    is the Monday the digest covers, as YYYY-MM-DD.

    A copy sent days early by hand (say on a Wednesday, for the week after)
    does not count: the calendar was not final then, so the scheduled run
    still sends. Only a send from the Sunday before that Monday onwards
    blocks a repeat.
    """
    if state.get("sent_week") != week:
        return False
    try:
        sent = datetime.fromisoformat(state.get("sent_at", ""))
        monday = datetime.strptime(week, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return False
    if sent.tzinfo is None:
        sent = sent.replace(tzinfo=timezone.utc)
    return sent >= monday - timedelta(days=2)


def record_error(module, message):
    """
    Remember what broke and how many runs in a row it has been broken.
    A single failure is noise; a persistent one is a real problem.
    """
    errs = load_json(ERROR_FILE, {})
    e = errs.get(module, {"count": 0})
    e["count"] = e.get("count", 0) + 1
    e["last"] = str(message)[:200]
    e["at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    errs[module] = e
    save_json(ERROR_FILE, errs)
    log(f"  recorded error [{module} x{e['count']}]: {message}")


def clear_error(module):
    """Recovered. Forget it so the heartbeat stays quiet."""
    errs = load_json(ERROR_FILE, {})
    if module in errs:
        del errs[module]
        save_json(ERROR_FILE, errs)
        log(f"  {module} recovered")


def self_heal():
    """
    Repairs what can actually be repaired automatically: corrupt or
    nonsensical state files. A parser that no longer matches its source
    cannot be fixed by retrying, so that case is reported instead.
    """
    fixed = []

    for path, default in ((SEEN_FILE, []), (QUEUE_FILE, []), (HEALTH_FILE, {})):
        try:
            raw = path.read_text() if path.exists() else None
            if raw is not None:
                json.loads(raw)
        except Exception:
            save_json(path, default)
            fixed.append(f"reset corrupt {path.name}")

    # A queue that never drains means something upstream is wrong; clearing
    # it lets discovery start clean rather than churning the same bad rows.
    q = load_json(QUEUE_FILE, [])
    if len(q) > 5000:
        save_json(QUEUE_FILE, q[-500:])
        fixed.append(f"trimmed runaway queue ({len(q)} entries)")

    if fixed:
        for f in fixed:
            log(f"self-heal: {f}")
    return fixed


# ---------------------------------------------------------------
# Heartbeat
# ---------------------------------------------------------------

# Modules that run in their own workflows. Each writes a state file with a
# last_ok timestamp on every successful run, plus last_error and fail_count
# when a run fails. Before 24 Sep 2026 the heartbeat only watched SEC forms
# and congress, so halts ran unmonitored and sat stalled for about 7 hours
# with nothing reporting it.
#
#   label          state file              limit (hours)
MODULE_CHECKS = [
    ("fear-greed", "fear_greed.json",      6),     # hourly
    ("trump",      "trump_state.json",     48),    # daily
    ("earnings",   "earnings_state.json",  192),   # weekly
    ("us-events",  "events_state.json",    192),   # weekly
    ("outcomes",   "outcomes_state.json",  3),     # window hours, see outcomes_window_hours()
]

# How each check is named in a heartbeat message. Display only: state files
# and first_seen.json keep the internal names. Added 18 Nov 2026; a stale
# Form 4 feed used to show as a bare "4".
HEALTH_NAMES = {
    "4": "Form 4", "144": "Form 144", "SC 13D": "13D", "SC 13G": "13G",
    "congress-house": "Congress", "outcomes": "Outcomes",
    "fear-greed": "Fear & Greed", "trump": "Trump",
    "earnings": "Earnings", "us-events": "US events",
    # module errors recorded inside monitor.py
    "fear_greed": "Fear & Greed", "sec_companies": "SEC tickers",
    "filings_unreadable": "SEC filings", "prune": "Housekeeping",
    "index_members": "Index lists",
}

# New York time, for the market calendar below. The halts staleness rule
# that used it went on 16 Dec 2026 with the halts module.
NY_TZ = ZoneInfo("America/New_York")

# ---- event outcomes staleness counts window time (16 Dec 2026) ----
# outcomes.yml runs only 06:00-20:00 New York on weekdays (Kick.gs every 5
# minutes, the cron as backup) and writes last_ok at least hourly while it
# runs. It is stale once more than OUTCOMES_STALE_HOURS of that window have
# passed since its last good run: quiet through a normal night or weekend,
# yet a job that died stays red at any hour. (First version, same day:
# never stale outside the window; the review found a dead job then looked
# fine whenever the 09:00 Singapore check ran.)
OUTCOMES_WINDOW_NY = (6 * 60, 20 * 60)        # minutes after midnight
OUTCOMES_STALE_HOURS = 3
OUTCOMES_MAX_DAYS = 14                        # beyond this, simply stale


def outcomes_window_hours(last_ok, now):
    """Hours of weekday 06:00-20:00 New York time between last_ok and now."""
    if last_ok >= now:
        return 0.0
    day, last = last_ok.astimezone(NY_TZ).date(), now.astimezone(NY_TZ).date()
    if (last - day).days > OUTCOMES_MAX_DAYS:
        return float(OUTCOMES_MAX_DAYS * 24)
    start, end = OUTCOMES_WINDOW_NY
    total = 0.0
    while day <= last:
        if day.weekday() < 5:
            ws = datetime(day.year, day.month, day.day, start // 60, start % 60, tzinfo=NY_TZ)
            we = datetime(day.year, day.month, day.day, end // 60, end % 60, tzinfo=NY_TZ)
            lo, hi = max(ws, last_ok), min(we, now)
            if hi > lo:
                total += (hi - lo).total_seconds() / 3600
        day += timedelta(days=1)
    return total


# How stale the SEC feeds and the House index may get before the heartbeat
# reports them. Both were 96 hours "to cover weekends", but EDGAR's feed
# answers around the clock: state/health.json was stamped every few minutes
# through Sat 14 and Sun 15 Nov 2026, and the longest gap between monitor
# runs in 45 days was 81 minutes. At 96 hours a dead filings monitor went
# unreported for four days. Lowered 18 Nov 2026.
FORMS_STALE_HOURS = 12
CONGRESS_STALE_HOURS = 48     # cron-only it runs about 3 times a day

_holiday_cache = {}


def _easter(year):
    """Easter Sunday, Gregorian calendar (anonymous algorithm)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 22 * m) // 451
    month = (h + m - 7 * n + 114) // 31
    day = (h + m - 7 * n + 114) % 31 + 1
    return date(year, month, day)


def _nth_weekday(year, month, weekday, n):
    """The n-th given weekday of a month (Monday = 0). n = -1 for the last."""
    if n > 0:
        d = date(year, month, 1)
        d += timedelta(days=(weekday - d.weekday()) % 7)
        return d + timedelta(weeks=n - 1)
    d = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def nyse_holidays(year):
    """
    NYSE full-day closures for a year, worked out from the exchange's rules
    rather than typed in. The old hand-typed list ended at 2027 and had to be
    extended every December. Checked against that list (ICE announcement,
    Nov 2024) in the tests.

    A holiday on a Sunday is observed on Monday. One on a Saturday is
    observed on the Friday before, except New Year's Day, which is not moved
    (NYSE Rule 7.2). One-off closures such as a day of mourning are not
    known here; on such a day the tighter open-market limit simply applies.
    """
    if year in _holiday_cache:
        return _holiday_cache[year]

    def observed(d, moves_to_friday=True):
        if d.weekday() == 6:
            return d + timedelta(days=1)
        if d.weekday() == 5:
            return d - timedelta(days=1) if moves_to_friday else None
        return d

    days = {
        observed(date(year, 1, 1), moves_to_friday=False),   # New Year's Day
        _nth_weekday(year, 1, 0, 3),                         # Martin Luther King
        _nth_weekday(year, 2, 0, 3),                         # Presidents' Day
        _easter(year) - timedelta(days=2),                   # Good Friday
        _nth_weekday(year, 5, 0, -1),                        # Memorial Day
        observed(date(year, 6, 19)),                         # Juneteenth
        observed(date(year, 7, 4)),                          # Independence Day
        _nth_weekday(year, 9, 0, 1),                         # Labor Day
        _nth_weekday(year, 11, 3, 4),                        # Thanksgiving
        observed(date(year, 12, 25)),                        # Christmas
    }
    days.discard(None)
    _holiday_cache[year] = days
    return days


def us_market_open(now):
    """True from 09:30 to 16:30 New York time on a trading day."""
    ny = now.astimezone(NY_TZ)
    if ny.weekday() >= 5 or ny.date() in nyse_holidays(ny.year):
        return False
    mins = ny.hour * 60 + ny.minute
    return 9 * 60 + 30 <= mins <= 16 * 60 + 30


# Older state files used other key names. Read whichever is present.
OK_KEYS = ("last_ok", "at", "last_sent", "sent")


def _age_hours(ts, now):
    try:
        d = datetime.fromisoformat(ts)
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return (now - d).total_seconds() / 3600
    except (TypeError, ValueError):
        return None


def seed_first_seen():
    """
    Record when each watched label first appeared.

    Called from the regular monitor run, which commits state. The heartbeat
    workflow is read-only and never commits, so if the heartbeat seeded this
    itself the ledger would reset on every run and the grace period would
    never expire.
    """
    labels = list(FORMS) + ["congress-house"] + [c[0] for c in MODULE_CHECKS]
    first_seen = load_json(FIRST_SEEN_FILE, {})
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    changed = False
    for lbl in labels:
        if lbl not in first_seen:
            first_seen[lbl] = now
            changed = True
    if changed:
        save_json(FIRST_SEEN_FILE, first_seen)


def heartbeat(now=None):
    """
    Silent when healthy. Any message means go and look.

    Covers SEC forms, congress, and every module in MODULE_CHECKS. A feed or
    module added recently gets FEED_GRACE_HOURS before it can be called
    broken, so adding something never triggers an instant false alarm.

    Returns True when the run should count as healthy for GitHub. It returns
    False, and the workflow run goes red, when Telegram itself is the thing
    that is broken: a red run is then the only way left to say so (GitHub
    emails the account owner about failed runs).
    """
    global OUTBOX_ENABLED
    OUTBOX_ENABLED = False        # this workflow never commits, see above
    tg_ok, tg_detail = telegram_check()
    if not tg_ok:
        log(f"heartbeat: TELEGRAM CHECK FAILED: {tg_detail}")

    health = load_json(HEALTH_FILE, {})
    now = now or datetime.now(timezone.utc)
    problems, ok = [], []

    # First-seen ledger drives the grace period. Seeded by the regular
    # monitor run; a label missing here is treated as brand new.
    first_seen = load_json(FIRST_SEEN_FILE, {})

    def in_grace(lbl):
        age = _age_hours(first_seen.get(lbl), now)
        # Not seeded yet means the monitor has not run since this label was
        # added. Give it the benefit of the doubt.
        return age is None or age < FEED_GRACE_HOURS

    # ---- SEC forms and congress ----
    cong = load_json(STATE_DIR / "congress_health.json", {})
    merged = dict(health)
    for k, v in cong.items():
        merged[f"congress-{k}"] = v

    for form in list(FORMS) + ["congress-house"]:
        if form in SUPPRESS_STALE:
            continue
        limit = (CONGRESS_STALE_HOURS if form.startswith("congress")
                 else FORMS_STALE_HOURS)
        age = _age_hours(merged.get(form), now)
        if age is None:
            if not in_grace(form):
                problems.append((form, "never reported"))
            continue
        if age > limit:
            problems.append((form, f"last ok {round(age)}h ago (limit {limit}h)"))
        else:
            ok.append(form)

    # ---- modules with their own state files ----
    for label, fname, limit in MODULE_CHECKS:
        st = load_json(STATE_DIR / fname, {})
        ts = next((st[k] for k in OK_KEYS if k in st), None)
        age = _age_hours(ts, now)
        err = st.get("last_error")
        if age is None:
            if not in_grace(label):
                problems.append((label, "never reported"
                                 + (f", {err[:34]}" if err else "")))
            continue
        counted = (outcomes_window_hours(now - timedelta(hours=age), now)
                   if label == "outcomes" else age)
        if counted > limit:
            detail = f"last ok {round(age)}h ago (limit {limit}h)"
            if err:
                detail += f", {err[:30]}"
            problems.append((label, detail))
        else:
            ok.append(label)

    # ---- modules erroring repeatedly inside monitor.py ----
    errs = load_json(ERROR_FILE, {})
    for mod, e in errs.items():
        if e.get("count", 0) >= 3:
            problems.append((mod, f"x{e['count']} {e.get('last', '')[:34]}"))

    # ---- alerts that could not be delivered ----
    # A module that cannot reach Telegram parks its messages in an outbox and
    # sends them on its next run. Anything still parked after an hour means
    # delivery is not recovering on its own.
    for path in sorted(STATE_DIR.glob("outbox_*.json")):
        box_items = load_json(path, [])
        if not isinstance(box_items, list) or not box_items:
            continue
        ages = [a for a in (_age_hours(i.get("at"), now) for i in box_items
                            if isinstance(i, dict)) if a is not None]
        if ages and max(ages) >= 1:
            who = path.stem.replace("outbox_", "")
            problems.append((f"{who} send",
                             f"{len(box_items)} alert"
                             f"{'' if len(box_items) == 1 else 's'} undelivered, "
                             f"oldest {round(max(ages))}h"))

    if not problems and tg_ok:
        log(f"heartbeat: {len(ok)} checks healthy, staying quiet")
        return True

    if not problems:
        # Telegram is the only thing wrong, and Telegram is how this would
        # be reported. Fail the run instead.
        return False

    rows = [(HEALTH_NAMES.get(name, name)[:13], detail)
            for name, detail in problems[:10]]
    # A module can be fresh yet erroring repeatedly (its state file is
    # stamped, its fetch keeps failing). It is a problem then, so it is not
    # also listed as fine. Fixed 18 Nov 2026.
    flagged = {HEALTH_NAMES.get(name, name) for name, _ in problems}
    still_ok = [HEALTH_NAMES.get(n, n) for n in ok
                if HEALTH_NAMES.get(n, n) not in flagged]
    rows += [None, ("Still ok", ", ".join(still_ok) if still_ok else "none")]
    sent = telegram(card("FILINGS NEED ATTENTION", rows, tag="HIGH",
                         sub=f"{len(problems)} problem"
                             f"{'' if len(problems) == 1 else 's'} found by "
                             "the heartbeat",
                         do="Open the Actions tab, run Diagnostics, and "
                            "send the output to Claude."), silent=False)
    if not sent:
        log("heartbeat: problems found and the warning could NOT be sent")
    return bool(sent and tg_ok)


# ---------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------

def main():
    if not SEC_USER_AGENT or "example.com" in SEC_USER_AGENT:
        log("SEC_USER_AGENT is not set. Add it as a repository secret.")
        sys.exit(1)

    ensure_files()

    if len(sys.argv) > 1 and sys.argv[1] == "fmtest":
        # Posts one real alert three ways so the colouring can be compared
        # in SCOUT. Run from Diagnostics. Safe to leave in.
        sample = [
            ("PRIORITY", "MEDIUM"),
            ("TICKER", "BSY"),
            ("COMPANY", "BENTLEY SYSTEMS INC"),
            ("ACTION", "SELL (proposed, not yet executed)"),
            ("VALUE", "$67.50M"),
            ("SALE DATE", "10/23/2026"),
            ("FILED", "23 Oct"),
        ]
        for tag, lang in (("A - old style", ""),
                          ("B - plaintext", "plaintext"),
                          ("C - text", "text")):
            telegram(box(f"FORMAT TEST {tag}", sample, lang=lang,
                         footer="Test only. Ignore."))
        log("fmtest: sent 3 messages")
        sys.exit(0)

    if len(sys.argv) > 1 and sys.argv[1] == "heartbeat":
        if not heartbeat():
            log("heartbeat: failing this run on purpose so GitHub reports it")
            sys.exit(1)
        return

    if len(sys.argv) > 1 and sys.argv[1] == "feeds":
        print("=== EDGAR FEED PROBE ===")
        # getcurrent only shows filings EDGAR has received recently. It
        # accepts filings roughly 06:00-22:00 ET, so a probe run overnight
        # will look empty for low volume forms even when nothing is wrong.
        et_hour = datetime.now(NY_TZ).hour
        window = "OPEN" if 6 <= et_hour < 22 else "CLOSED (expect thin results)"
        print(f"  US Eastern time: {et_hour:02d}:xx   "
              f"EDGAR filing window: {window}")
        print()
        health = load_json(HEALTH_FILE, {})
        def probe(url):
            text = fetch(url)
            if not text:
                return None
            try:
                return find_all(ET.fromstring(text), "entry")
            except ET.ParseError:
                return None

        def accessions(es):
            out = []
            for e in es or []:
                l = find_one(e, "link")
                m = re.search(r"(\d{10}-\d{2}-\d{6})",
                              l.get("href", "") if l is not None else "")
                if m:
                    out.append(m.group(1))
            return out

        # Paging check. discover() reads a second page when the first is all
        # new, which only helps if EDGAR honours `start`. Two pages that
        # share no filings prove it does.
        p1 = accessions(probe(feed_url("4", start=0, count=40)))
        p2 = accessions(probe(feed_url("4", start=40, count=40)))
        if p1 and p2:
            shared = len(set(p1) & set(p2))
            print(f"  paging   page 1: {len(p1)}, page 2: {len(p2)}, "
                  f"shared: {shared}   "
                  f"{'OK' if shared < len(p2) else 'NOT HONOURED (harmless, no extra reach)'}")
        else:
            print(f"  paging   could not be checked "
                  f"(page 1: {len(p1)}, page 2: {len(p2)})")
        print()

        for query, produces in FEED_QUERIES:
            entries = probe(feed_url(query, count=40))
            form = query
            last = health.get(form, "never")
            if entries is None:
                print(f"  {form:8} FETCH FAILED")
                continue
            print(f"  {form:8} {len(entries):3} entries   last healthy: {last}")
            for e in entries[:2]:
                t = find_one(e, "title")
                print(f"           {(t.text or '')[:72]}")

            if len(entries) == 0:
                print(f"           trying variants for {form}:")
                variants = [form.replace(" ", "+"), requests.utils.quote(form),
                            form.replace(" ", ""), form.split()[-1],
                            form.replace(" ", "+")[:5]]
                for v in dict.fromkeys(variants):
                    got = probe("https://www.sec.gov/cgi-bin/browse-edgar"
                                f"?action=getcurrent&type={v}"
                                "&company=&dateb=&owner=include&count=20"
                                "&output=atom")
                    print(f"             type={v!r:12} -> "
                          f"{len(got) if got is not None else 'error'}")
                rows = daily_index_entries(form)
                print(f"             daily index    -> {len(rows)}")
                for r in rows[:2]:
                    print(f"               {r['filed']}  {r['company'][:44]}")
        print("=== END ===")
        return

    if len(sys.argv) > 1 and sys.argv[1] == "stakes":
        print("=== STAKE FILING SOURCE PROBE ===")
        et = datetime.now(NY_TZ).hour
        print(f"  US Eastern: {et:02d}:xx  "
              f"({'window open' if 6 <= et < 22 else 'window CLOSED'})")

        def count_atom(url):
            t = fetch(url)
            if not t:
                return "fetch failed"
            try:
                es = find_all(ET.fromstring(t), "entry")
            except ET.ParseError:
                return "unparseable"
            forms = {}
            for e in es:
                ti = find_one(e, "title")
                f = ((ti.text or "").split(" - ", 1)[0].strip()
                     if ti is not None else "?")
                forms[f] = forms.get(f, 0) + 1
            return f"{len(es)} entries {forms}"

        print("\n[A] getcurrent, owner parameter variants")
        for owner in ("include", "only", "exclude"):
            u = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent"
                 f"&type=SC+13&company=&dateb=&owner={owner}"
                 "&count=100&output=atom")
            print(f"    owner={owner:8} -> {count_atom(u)}")

        print("\n[B] getcurrent, no type filter (what forms appear at all)")
        u = ("https://www.sec.gov/cgi-bin/browse-edgar?action=getcurrent"
             "&type=&company=&dateb=&owner=include&count=100&output=atom")
        print(f"    {count_atom(u)}")

        print("\n[C] daily index, last 4 completed weekdays")
        today = datetime.now(timezone.utc).date()
        for back in range(1, 6):
            day = today - timedelta(days=back)
            if day.weekday() >= 5:
                continue
            q = (day.month - 1) // 3 + 1
            for kind in ("form", "master"):
                u = (f"https://www.sec.gov/Archives/edgar/daily-index/"
                     f"{day.year}/QTR{q}/{kind}.{day.strftime('%Y%m%d')}.idx")
                t = fetch(u)
                if not t:
                    print(f"    {day} {kind:6} -> unavailable")
                    continue
                d13 = sum(1 for l in t.splitlines()
                          if l.startswith("SC 13D"))
                g13 = sum(1 for l in t.splitlines()
                          if l.startswith("SC 13G"))
                print(f"    {day} {kind:6} -> {len(t.splitlines())} lines, "
                      f"SC 13D={d13}, SC 13G={g13}")
                if d13 or g13:
                    for l in t.splitlines():
                        if l.startswith(("SC 13D", "SC 13G")):
                            print(f"        {l[:100]}")
                            break
                break

        print("\n[D] full text search API")
        for form in ("SC 13D", "SC 13G"):
            u = ("https://efts.sec.gov/LATEST/search-index?q=%22the%22"
                 f"&forms={form.replace(' ', '%20')}")
            t = fetch(u, is_sec=False)
            if not t:
                print(f"    {form} -> fetch failed")
                continue
            try:
                total = json.loads(t).get("hits", {}).get("total", {})
                print(f"    {form} -> hits {total}")
            except ValueError:
                print(f"    {form} -> non-JSON ({t[:60]})")

        print("\n=== END ===")
        return

    if len(sys.argv) > 1 and sys.argv[1] == "fng":
        d = fetch_fng()
        if not d:
            print("FEAR & GREED: FAILED. CNN blocked the request or changed "
                  "its payload. Check state/errors.json.")
        else:
            print(f"FEAR & GREED: OK. score={d['score']} rating={d['rating']}")
            print(f"  prev close={d.get('prev_close')} "
                  f"1w={d.get('week_ago')} 1m={d.get('month_ago')}")
            prev = load_json(FNG_STATE, {})
            print(f"  stored level: {prev.get('rating') or 'none yet'}")
        return

    self_heal()
    seed_first_seen()
    flush_outbox()

    # Fear and greed moves slowly. Checking once an hour is plenty.
    if due("fear_greed", 55):
        try:
            check_fear_greed()
        except Exception as e:
            record_error("fear_greed", str(e))

    # Monthly: the S&P 500 and Nasdaq-100 member lists (16 Dec 2026).
    try:
        refresh_index_members()
    except Exception as e:
        record_error("index_members", str(e))

    seen = load_json(SEEN_FILE, [])
    seen_set = set(seen)
    queue = discover(seen_set)
    drain(queue, seen)

    # Housekeeping once an hour.
    if due("prune", 55):
        # Housekeeping must never take a run down with it. A failure here
        # previously crashed the job before the commit step, so nothing was
        # saved and the same crash repeated on every run.
        for p, hdr, days in ((BUYS_CSV, BUYS_HEADER, 180),
                             (ALERTS_CSV, ALERTS_HEADER, 365)):
            try:
                prune_csv(p, hdr, days)
            except Exception as e:
                record_error("prune", f"{p.name}: {e}")
            else:
                clear_error("prune")
        log("pruned rolling windows")

    log("done")


if __name__ == "__main__":
    main()
