"""outcomes.py: event outcomes (Fed, CPI, PPI, jobs and the other US figures)
and earnings results."""

import base64
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import monitor
import outcomes
from conftest import body_of, rows_of

UTC = timezone.utc
NY = ZoneInfo("America/New_York")


def fig(label, actual, expected="", word=""):
    """A table line as the card draws it: label, actual, expected, word."""
    return f"{label:<11}{actual:>6} {expected:>5} {word}".rstrip()


def outcome(title, sub, *rows):
    """The whole expected card: bold title and tag, subtitle, block."""
    name, _, tag = title.partition(" | ")
    head = f"<b>{name}</b>" + (f" · {tag}" if tag else "")
    return (f"{head}\n{sub}\n"
            '<pre><code class="language-plaintext">' + "\n".join(rows)
            + "</code></pre>")


HEAD = " " * 11 + "Actual  Exp."


def ny(y, mo, d, h, mi=0):
    return datetime(y, mo, d, h, mi, tzinfo=NY).astimezone(UTC)


def ev(title, when, forecast="", previous="", country="USD", impact="High"):
    return {"title": title, "country": country, "impact": impact,
            "date": when.astimezone(NY).isoformat(), "forecast": forecast,
            "previous": previous}


# 10 Dec 2026, 08:30 New York (13:30 UTC, 21:30 Singapore).
CPI_AT = ny(2026, 12, 10, 8, 30)
PPI_AT = ny(2026, 12, 15, 8, 30)
JOBS_AT = ny(2026, 12, 4, 8, 30)
FED_AT = ny(2026, 12, 9, 14, 0)


def bars_around(when, before, after, complete=True):
    """5-minute bars: flat at `before` up to the release, `after` from the
    bar that starts 10 minutes after it."""
    out = []
    t = when - timedelta(minutes=30)
    last = when + timedelta(minutes=15 if complete else 10)
    while t <= last:
        out.append((t, before if t < when + timedelta(minutes=10) else after))
        t += timedelta(minutes=5)
    return out


class World:
    """Fake calendar, BLS, Fed, Yahoo and earnings, with call counts."""

    def __init__(self):
        self.feed = []
        self.bls = {}              # series -> {(year, month): value}
        self.fed = None
        self.bars = {}             # symbol -> [(datetime, close)]
        self.earn = {}             # ticker -> [{"when", "estimate", "reported"}]
        self.pages = {}            # url -> text (the BEA's feed and pages)
        self.yahoo = []            # [(name, time, actual)] of Yahoo's calendar
        self.calls = {"feed": 0, "bls": 0, "fed": 0, "bars": 0, "earn": 0,
                      "pages": 0, "yahoo": 0}
        self.bls_args = []

    def fetch_calendar(self):
        self.calls["feed"] += 1
        return self.feed

    def bls_fetch(self, series, start_year, end_year):
        self.calls["bls"] += 1
        self.bls_args.append((tuple(series), start_year, end_year))
        return {s: dict(self.bls.get(s, {})) for s in series}

    def fed_statement(self, when):
        self.calls["fed"] += 1
        return self.fed

    def _get_text(self, url):
        self.calls["pages"] += 1
        return self.pages.get(url)

    def yahoo_calendar(self, when):
        self.calls["yahoo"] += 1
        return list(self.yahoo)

    def yahoo_bars(self, symbol, start, end):
        self.calls["bars"] += 1
        return [b for b in self.bars.get(symbol, []) if start <= b[0] <= end]

    def earnings_rows(self, ticker):
        self.calls["earn"] += 1
        rows = self.earn.get(ticker)
        if isinstance(rows, Exception):
            raise rows
        return rows


@pytest.fixture
def world(tg, monkeypatch):
    w = World()
    monkeypatch.setattr(monitor, "OUTBOX_NAME", "outcomes")
    for name in ("fetch_calendar", "bls_fetch", "fed_statement", "yahoo_bars",
                 "earnings_rows", "_get_text", "yahoo_calendar"):
        monkeypatch.setattr(outcomes, name, getattr(w, name))
    monkeypatch.setattr(outcomes, "MY_TICKERS", frozenset())
    return w


def state():
    return json.loads(outcomes.STATE_FILE.read_text())


def cpi_world(w, head=(337.476, 338.825), core=(339.900, 340.920),
              forecast=("0.3%", "0.3%"), move=(7000.0, 6968.5)):
    w.feed = [ev("CPI m/m", CPI_AT, forecast[0], "0.2%"),
              ev("Core CPI m/m", CPI_AT, forecast[1], "0.2%"),
              ev("Business Inventories m/m", CPI_AT, "0.1%", "0.2%"),
              ev("CPI m/m", CPI_AT, "0.2%", "0.2%", country="EUR")]
    w.bls = {"CUSR0000SA0": {(2026, 10): head[0], (2026, 11): head[1]},
             "CUSR0000SA0L1E": {(2026, 10): core[0], (2026, 11): core[1]}}
    w.bars["ES=F"] = bars_around(CPI_AT, *move)


# ------------------------------------------------------------ calendar

def test_tracked_events_become_one_release_per_kind_and_time(world):
    cpi_world(world)
    rel = outcomes.releases_from_feed(world.feed)
    assert list(rel) == ["CPI|2026-12-10T13:30Z"]
    r = rel["CPI|2026-12-10T13:30Z"]
    assert r["kind"] == "CPI" and r["when"] == "2026-12-10T13:30:00+00:00"
    assert r["parts"] == {"headline": {"forecast": "0.3%", "previous": "0.2%"},
                          "core": {"forecast": "0.3%", "previous": "0.2%"}}


def test_titles_for_every_tracked_release():
    feed = [ev("PPI m/m", PPI_AT), ev("Core PPI m/m", PPI_AT),
            ev("Non-Farm Employment Change", JOBS_AT, "50K"),
            ev("Unemployment Rate", JOBS_AT, "4.5%"),
            ev("Federal Funds Rate", FED_AT, "4.25%", "4.00%"),
            ev("FOMC Statement", FED_AT), ev("Average Hourly Earnings m/m", JOBS_AT)]
    rel = outcomes.releases_from_feed(feed)
    assert sorted((r["kind"], sorted(r["parts"])) for r in rel.values()) == [
        ("FED", ["rate"]), ("JOBS", ["payrolls", "unemployment", "wages"]),
        ("PPI", ["core", "headline"])]


def test_calendar_is_cached_and_read_again_every_six_hours(world):
    cpi_world(world)
    start = CPI_AT - timedelta(days=2)
    outcomes.run(now=start)
    outcomes.run(now=start + timedelta(hours=5))
    assert world.calls["feed"] == 1
    outcomes.run(now=start + timedelta(hours=6, minutes=1))
    assert world.calls["feed"] == 2
    assert outcomes.CALENDAR_REFRESH_H == 6


def test_a_run_with_nothing_due_touches_no_source(world):
    cpi_world(world)
    outcomes.run(now=CPI_AT - timedelta(hours=1))          # reads the calendar
    for k in world.calls:
        world.calls[k] = 0
    outcomes.run(now=CPI_AT - timedelta(minutes=30))
    assert not any(world.calls.values())


def test_a_failed_calendar_read_keeps_the_last_one(world):
    cpi_world(world)
    outcomes.run(now=CPI_AT - timedelta(hours=7))
    world.feed = None
    outcomes.run(now=CPI_AT + timedelta(minutes=20))
    assert world.calls["bls"] == 1 and len(monitor_texts()) == 1   # cached CPI ran


# ----------------------------------------------------------- CPI and PPI

def test_cpi_outcome_message(world):
    cpi_world(world)
    outcomes.run(now=CPI_AT + timedelta(minutes=5))         # too early
    assert world.calls["bls"] == 0 and monitor_texts() == []
    outcomes.run(now=CPI_AT + timedelta(minutes=26))
    assert body_of(monitor_texts()[0]) == (
        outcome("CPI | BEARISH", "Consumer prices · 21:30 SGT 10 Dec", HEAD,
                "Headline     0.4%  0.3% Hotter",
                "Core         0.3%  0.3% In line",
                "",
                "S&amp;P fut    -0.45% in 15 min"))
    outcomes.run(now=CPI_AT + timedelta(minutes=31))         # sent once only
    assert len(monitor_texts()) == 1
    assert "CPI|2026-12-10T13:30Z" in state()["sent"]


def monitor_texts():
    return [p["text"] for p in monitor.session.sent]


def test_ppi_core_is_final_demand_less_foods_and_energy(world):
    world.feed = [ev("PPI m/m", PPI_AT, "-0.1%", "0.3%"),
                  ev("Core PPI m/m", PPI_AT, "0.2%", "0.3%")]
    world.bls = {"WPSFD4": {(2026, 10): 159.931, (2026, 11): 159.731},
                 "WPSFD49104": {(2026, 10): 156.299, (2026, 11): 156.991}}
    world.bars["ES=F"] = bars_around(PPI_AT, 7112.25, 7092.75)
    outcomes.run(now=PPI_AT + timedelta(minutes=26))
    assert body_of(monitor_texts()[0]) == (
        outcome("PPI | LITTLE REACTION", "Producer prices · 21:30 SGT 15 Dec", HEAD,
                "Headline    -0.1% -0.1% In line",
                "Core         0.4%  0.2% Hotter",
                "",
                "S&amp;P fut    -0.27% in 15 min"))
    assert world.bls_args[0][0] == ("WPSFD4", "WPSFD49104")


def test_cooler_and_missing_forecast(world):
    cpi_world(world, head=(337.476, 337.196), forecast=("0.1%", ""))
    outcomes.run(now=CPI_AT + timedelta(minutes=26))
    rows = rows_of(monitor_texts()[0])
    assert fig("Headline", "-0.1%", "0.1%", "Cooler") in rows
    assert fig("Core", "0.3%", "n/a") in rows


def test_figure_not_out_yet_is_tried_again_each_run_then_sent_once(world):
    cpi_world(world)
    world.bls["CUSR0000SA0"].pop((2026, 11))
    world.bls["CUSR0000SA0L1E"].pop((2026, 11))
    outcomes.run(now=CPI_AT + timedelta(minutes=20))
    outcomes.run(now=CPI_AT + timedelta(minutes=25))
    assert monitor_texts() == [] and world.calls["bls"] == 2
    cpi_world(world)
    outcomes.run(now=CPI_AT + timedelta(minutes=30))
    assert len(monitor_texts()) == 1


def test_no_official_figure_after_three_hours_gives_up_once_and_says_so(world):
    cpi_world(world)
    world.bls = {}
    outcomes.run(now=CPI_AT + timedelta(minutes=179))
    assert monitor_texts() == []
    outcomes.run(now=CPI_AT + timedelta(minutes=181))
    outcomes.run(now=CPI_AT + timedelta(minutes=186))
    assert len(monitor_texts()) == 1
    assert body_of(monitor_texts()[0]) == (
        outcome("CPI | NO FIGURE", "Consumer prices · 21:30 SGT 10 Dec",
                "Status     no official figure 3",
                "           hours after the",
                "           release") + "\n<b>Do:</b> Check bls.gov.")
    st = state()
    assert "CPI|2026-12-10T13:30Z" in st["gave_up"]
    assert "CPI" in st["last_error"] and st["fail_count"] >= 1
    assert outcomes.OUTCOME_GIVE_UP_MIN == 180


def test_futures_bars_late_wait_then_send_without_the_move(world):
    cpi_world(world)
    world.bars["ES=F"] = bars_around(CPI_AT, 7000.0, 7020.0, complete=False)
    outcomes.run(now=CPI_AT + timedelta(minutes=30))
    assert monitor_texts() == []                         # waits for the bar
    outcomes.run(now=CPI_AT + timedelta(minutes=61))
    assert body_of(monitor_texts()[0]).startswith("<b>CPI</b>\n")     # no tag
    assert rows_of(monitor_texts()[0])[-1] == "S&amp;P fut    not available"
    assert outcomes.MARKET_WAIT_MIN == 60


@pytest.mark.parametrize("after,shown,label", [
    (7021.0, "+0.30%", "BULLISH"), (7020.3, "+0.29%", "LITTLE REACTION"),
    (6979.0, "-0.30%", "BEARISH"), (6979.7, "-0.29%", "LITTLE REACTION"),
])
def test_reaction_labels_use_the_shown_number(world, after, shown, label):
    cpi_world(world, move=(7000.0, after))
    outcomes.run(now=CPI_AT + timedelta(minutes=26))
    assert body_of(monitor_texts()[0]).startswith(f"<b>CPI</b> · {label}\n")
    assert rows_of(monitor_texts()[0])[-1] == f"S&amp;P fut    {shown} in 15 min"
    assert (outcomes.BULLISH_PCT, outcomes.BEARISH_PCT) == (0.3, -0.3)


@pytest.mark.parametrize("minutes", [26, 120])
def test_every_message_says_when_the_release_was(world, minutes):
    cpi_world(world)
    outcomes.run(now=CPI_AT + timedelta(minutes=minutes))
    assert body_of(monitor_texts()[0]).split("\n")[1] == "Consumer prices · 21:30 SGT 10 Dec"


def test_a_release_a_day_old_is_dropped_quietly(world):
    cpi_world(world)
    outcomes.run(now=CPI_AT - timedelta(hours=1))
    outcomes.run(now=CPI_AT + timedelta(hours=25))
    assert monitor_texts() == [] and world.calls["bls"] == 0
    assert "CPI|2026-12-10T13:30Z" in state()["gave_up"]


def test_bls_reference_month_across_new_year(world):
    jan = ny(2027, 1, 13, 8, 30)
    world.feed = [ev("CPI m/m", jan, "0.2%"), ev("Core CPI m/m", jan, "0.3%")]
    world.bls = {"CUSR0000SA0": {(2026, 11): 100.0, (2026, 12): 100.2},
                 "CUSR0000SA0L1E": {(2026, 11): 100.0, (2026, 12): 100.3}}
    world.bars["ES=F"] = bars_around(jan, 7000.0, 7000.0)
    outcomes.run(now=jan + timedelta(minutes=26))
    assert fig("Headline", "0.2%", "0.2%", "In line") in rows_of(monitor_texts()[0])
    assert world.bls_args[0][1:] == (2025, 2026)      # a year back, for y/y


# --------------------------------------------------------------- jobs

def jobs_world(w, payrolls=(159071, 159135), rate=4.6, forecast=("50K", "4.5%")):
    w.feed = [ev("Non-Farm Employment Change", JOBS_AT, forecast[0], "22K"),
              ev("Unemployment Rate", JOBS_AT, forecast[1], "4.4%")]
    w.bls = {"CES0000000001": {(2026, 10): payrolls[0], (2026, 11): payrolls[1]},
             "LNS14000000": {(2026, 10): 4.4, (2026, 11): rate}}
    w.bars["ES=F"] = bars_around(JOBS_AT, 7000.0, 7008.4)


def test_jobs_outcome_message(world):
    jobs_world(world)
    outcomes.run(now=JOBS_AT + timedelta(minutes=26))
    assert body_of(monitor_texts()[0]) == (
        outcome("JOBS | LITTLE REACTION", "Monthly jobs report · 21:30 SGT 4 Dec", HEAD,
                "Payrolls     +64K  +50K Stronger",
                "Jobless      4.6%  4.5% Weaker",
                "",
                "S&amp;P fut    +0.12% in 15 min"))


def test_payrolls_within_10k_are_in_line_and_a_fall_is_weaker(world):
    jobs_world(world, payrolls=(159071, 159125), rate=4.4)
    outcomes.run(now=JOBS_AT + timedelta(minutes=26))
    rows = rows_of(monitor_texts()[0])
    assert fig("Payrolls", "+54K", "+50K", "In line") in rows
    assert fig("Jobless", "4.4%", "4.5%", "Stronger") in rows
    assert outcomes.PAYROLLS_IN_LINE_K == 10


def test_negative_payrolls(world):
    jobs_world(world, payrolls=(159215, 159209), forecast=("-10K", "4.5%"))
    outcomes.run(now=JOBS_AT + timedelta(minutes=26))
    assert fig("Payrolls", "-6K", "-10K", "In line") in rows_of(monitor_texts()[0])


# ---------------------------------------------------------------- Fed

STATEMENTS = {
    "hike": ("The Federal Open Market Committee approved the following statement "
             "for release by a 12-0 vote: The Committee decided to raise the target "
             "range for the federal funds rate by 1/4 percentage point to 4 to 4-1/4 "
             "percent, in support of the Federal Reserve's dual mandate."),
    "hold": ("The Committee decided to maintain the target range for the federal "
             "funds rate at 3-3/4 to 4 percent, in support of its goals. Voting "
             "against was Beth M. Hammack, who preferred to raise the target range "
             "for the federal funds rate by 1/4 percentage point at this meeting."),
    "cut": ("The Committee decided to lower the target range for the federal funds "
            "rate by 1/2 percentage point to 3-1/2 to 3-3/4 percent."),
}


def test_fed_statement_sentence_is_read_not_the_dissent():
    p = outcomes.parse_fed_statement
    assert p(STATEMENTS["hike"]) == {"action": "Hike", "change": 0.25, "low": 4.0, "high": 4.25}
    assert p(STATEMENTS["hold"]) == {"action": "Hold", "change": 0.0, "low": 3.75, "high": 4.0}
    assert p(STATEMENTS["cut"]) == {"action": "Cut", "change": 0.5, "low": 3.5, "high": 3.75}
    assert p("<p>no decision here</p>") is None


def fed_world(w, decision, forecast="4.25%", previous="4.00%", move=(7000.0, 6968.0)):
    w.feed = [ev("Federal Funds Rate", FED_AT, forecast, previous)]
    w.fed = decision
    w.bars["ES=F"] = bars_around(FED_AT, *move)


def test_fed_rate_outcome_message(world):
    fed_world(world, outcomes.parse_fed_statement(STATEMENTS["hike"]))
    outcomes.run(now=FED_AT + timedelta(minutes=26))
    assert body_of(monitor_texts()[0]) == (
        outcome("FED RATE | BEARISH", "Fed decision · 03:00 SGT 10 Dec",
                "Decision   Hike 0.25%",
                "Rate       4.00-4.25%",
                "Expected   a hike · In line",
                "",
                "S&amp;P fut    -0.46% in 15 min"))
    assert monitor.session.sent[0]["disable_notification"] is False   # buzzes


def test_fed_surprise_and_hold_wording(world):
    fed_world(world, outcomes.parse_fed_statement(STATEMENTS["hold"]),
              forecast="3.75%", previous="4.00%")
    outcomes.run(now=FED_AT + timedelta(minutes=26))
    assert rows_of(monitor_texts()[0])[:3] == [
        "Decision   Hold", "Rate       3.75-4.00%", "Expected   a cut · Surprise"]


def test_fed_statement_not_out_yet_waits(world):
    fed_world(world, None)
    outcomes.run(now=FED_AT + timedelta(minutes=20))
    assert monitor_texts() == [] and world.calls["fed"] == 1


FED_FEED = """﻿<?xml version="1.0" encoding="utf-8" ?><rss version="2.0"><channel>
<item><title>Federal Reserve issues FOMC statement</title>
<link><![CDATA[https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm]]></link>
<pubDate><![CDATA[Wed, 9 Dec 2026 19:00:00 GMT]]></pubDate></item>
<item><title>Federal Reserve issues FOMC statement</title>
<link><![CDATA[https://evil.example.com/monetary20261209a.htm]]></link>
<pubDate><![CDATA[Wed, 9 Dec 2026 19:00:00 GMT]]></pubDate></item>
<item><title>Federal Reserve issues FOMC statement</title>
<link><![CDATA[https://www.federalreserve.gov/newsevents/pressreleases/monetary20261028a.htm]]></link>
<pubDate><![CDATA[Wed, 28 Oct 2026 18:00:00 GMT]]></pubDate></item>
</channel></rss>"""


def test_fed_feed_gives_the_statement_link_of_that_day_from_the_fed_only():
    links = outcomes.statement_links(FED_FEED, FED_AT)
    assert links == ["https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm"]
    assert outcomes.statement_links(FED_FEED, ny(2026, 11, 4, 14)) == []
    assert outcomes.statement_links("not xml", FED_AT) == []


# ---------------------------------------------------------- futures move

def test_futures_move_needs_the_bar_after_the_window_to_be_complete(world):
    world.bars["ES=F"] = bars_around(CPI_AT, 7000.0, 7029.4)
    assert round(outcomes.futures_move(CPI_AT), 2) == 0.42
    world.bars["ES=F"] = bars_around(CPI_AT, 7000.0, 7029.4, complete=False)
    assert outcomes.futures_move(CPI_AT) is None
    world.bars["ES=F"] = []
    assert outcomes.futures_move(CPI_AT) is None


# ------------------------------------------------------------- earnings

AFTER_CLOSE = ny(2026, 12, 14, 16, 0)       # after the close
PRE_LIKE = ny(2026, 12, 15, 6, 0)         # before the open


def stock_bars(day_close, day, post=None, pre=None, prev_close=None):
    """5-minute bars for one ticker: the regular session of `day` at
    day_close, optional pre-market and after-hours prices on `day`, and
    the previous day's regular close."""
    out = []
    prev = day - timedelta(days=1)
    if prev_close is not None:
        out.append((datetime(prev.year, prev.month, prev.day, 15, 55, tzinfo=NY).astimezone(UTC), prev_close))
    if pre is not None:
        for m in (5, 30, 60):
            out.append((datetime(day.year, day.month, day.day, 6, 0, tzinfo=NY).astimezone(UTC)
                        + timedelta(minutes=m), pre))
    for h, mi in ((9, 30), (12, 0), (15, 55)):
        out.append((datetime(day.year, day.month, day.day, h, mi, tzinfo=NY).astimezone(UTC), day_close))
    if post is not None:
        for m in (5, 30, 60):
            out.append((datetime(day.year, day.month, day.day, 16, 0, tzinfo=NY).astimezone(UTC)
                        + timedelta(minutes=m), post))
    return sorted(out)


@pytest.fixture
def mine(world, monkeypatch):
    monkeypatch.setattr(outcomes, "MY_TICKERS", monitor.parse_tickers("ZZQA,ZZQB,ZZQC"))
    world.earn = {"ZZQA": [{"when": AFTER_CLOSE, "estimate": 0.85, "reported": None},
                           {"when": AFTER_CLOSE - timedelta(days=91), "estimate": 0.8, "reported": 0.82}],
                  "ZZQB": [{"when": AFTER_CLOSE + timedelta(days=40), "estimate": 1.0, "reported": None}],
                  "ZZQC": None}                       # an ETF: Yahoo has no dates
    world.bars["ZZQA"] = stock_bars(100.0, datetime(2026, 12, 14), post=104.2)
    return world


def test_no_my_tickers_means_no_earnings_work_at_all(world):
    outcomes.run(now=AFTER_CLOSE + timedelta(hours=1))
    assert world.calls["earn"] == 0 and "earnings" not in state()


def test_earnings_result_message_after_the_close(mine):
    outcomes.run(now=AFTER_CLOSE - timedelta(hours=8))          # morning: dates read
    assert mine.calls["earn"] == 3
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=10))       # not reported yet
    assert monitor_texts() == []
    mine.earn["ZZQA"][0]["reported"] = 0.95
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=40))
    assert body_of(monitor_texts()[0]) == (
        outcome("EARNINGS · ZZQA | BEAT", "Quarterly result",
                "EPS         $0.95",
                "Expected    $0.85",
                "After hours +4.2%"))
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=45))
    assert len(monitor_texts()) == 1                          # once per report


def test_dates_are_read_once_per_new_york_day(mine):
    outcomes.run(now=AFTER_CLOSE - timedelta(hours=8))
    outcomes.run(now=AFTER_CLOSE - timedelta(hours=7))
    assert mine.calls["earn"] == 3
    outcomes.run(now=AFTER_CLOSE + timedelta(hours=17))         # next New York day
    assert mine.calls["earn"] >= 6


def test_pre_market_report_is_measured_against_the_previous_close(mine):
    mine.earn = {"ZZQA": [{"when": PRE_LIKE, "estimate": -0.15, "reported": -0.12}]}
    mine.bars["ZZQA"] = stock_bars(50.0, datetime(2026, 12, 15), pre=51.05, prev_close=50.0)
    outcomes.run(now=PRE_LIKE + timedelta(minutes=45))
    assert body_of(monitor_texts()[0]) == (
        outcome("EARNINGS · ZZQA | BEAT", "Quarterly result",
                "EPS        -$0.12",
                "Expected   -$0.15",
                "Pre-market +2.1%"))


@pytest.mark.parametrize("reported,word", [(0.80, "MISS"), (0.85, "IN LINE"), (0.855, "IN LINE"),
                                           (0.87, "BEAT")])
def test_beat_miss_in_line(mine, reported, word):
    mine.earn["ZZQA"][0]["reported"] = reported
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=40))
    assert body_of(monitor_texts()[0]).startswith(f"<b>EARNINGS · ZZQA</b> · {word}\n")


def test_no_after_hours_trade_yet_waits_then_says_so(mine):
    mine.earn["ZZQA"][0]["reported"] = 0.95
    mine.bars["ZZQA"] = stock_bars(100.0, datetime(2026, 12, 14))
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=40))
    assert monitor_texts() == []
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=91))
    assert rows_of(monitor_texts()[0])[-1] == "After hours no trades yet"


def test_no_eps_after_18_hours_gives_up_quietly(mine):
    outcomes.run(now=AFTER_CLOSE + timedelta(hours=19))
    assert monitor_texts() == []
    assert outcomes.load_earnings(state())["gave_up"] == ["ZZQA|2026-12-14"]


def test_earnings_message_is_never_put_in_the_public_outbox(mine, monkeypatch):
    mine.earn["ZZQA"][0]["reported"] = 0.95
    monkeypatch.setattr(monitor, "_telegram_down", True)
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=40))
    assert not (monitor.STATE_DIR / "outbox_outcomes.json").exists()
    monkeypatch.setattr(monitor, "_telegram_down", False)
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=45))       # tried again
    assert len(monitor_texts()) == 1


def test_the_public_state_file_never_shows_my_tickers(mine, capsys):
    mine.earn["ZZQB"] = RuntimeError("ZZQB: possibly delisted; no earnings dates found")
    outcomes.run(now=AFTER_CLOSE - timedelta(hours=8))
    mine.earn["ZZQA"][0]["reported"] = 0.95
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=40))
    outcomes.run(now=AFTER_CLOSE + timedelta(hours=19))
    st = state()
    blob = st.pop("earnings")
    text = json.dumps(st)                     # everything but the sealed blob
    out = capsys.readouterr()
    for t in ("ZZQA", "ZZQB", "ZZQC", "zzqa"):
        assert t not in text, t
        assert t not in out.out and t not in out.err, t
    with pytest.raises(ValueError):
        json.loads(base64.b64decode(blob))                    # not readable as is
    assert outcomes.unseal(blob, outcomes.cache_key(outcomes.MY_TICKERS))["sent"]
    assert len(monitor_texts()) == 1                          # the message itself is fine


def test_sealed_cache_round_trip_and_tamper():
    key = outcomes.cache_key(frozenset({"ZZQA"}))
    blob = outcomes.seal({"a": [1, 2]}, key)
    assert outcomes.unseal(blob, key) == {"a": [1, 2]}
    assert outcomes.unseal(blob, outcomes.cache_key(frozenset({"ZZQB"}))) is None
    raw = bytearray(base64.b64decode(blob))
    raw[20] ^= 1
    assert outcomes.unseal(base64.b64encode(bytes(raw)).decode(), key) is None
    assert outcomes.unseal("not base64!", key) is None and outcomes.unseal(None, key) is None
    assert outcomes.seal({"a": 1}, key) != outcomes.seal({"a": 1}, key)   # fresh nonce


# --------------------------------------------------------- state, health

def test_last_ok_is_written_but_not_on_every_quiet_run(world):
    cpi_world(world)
    t0 = CPI_AT - timedelta(hours=3)
    outcomes.run(now=t0)
    first = state()["last_ok"]
    outcomes.run(now=t0 + timedelta(minutes=5))
    assert state()["last_ok"] == first                     # no commit every 5 minutes
    outcomes.run(now=t0 + timedelta(minutes=61))
    assert state()["last_ok"] != first
    assert outcomes.STAMP_EVERY_MIN == 60


def test_a_calendar_unreadable_for_12_hours_stops_the_health_stamp(world):
    cpi_world(world)
    t0 = CPI_AT - timedelta(days=2)
    outcomes.run(now=t0)
    world.feed = None
    outcomes.run(now=t0 + timedelta(hours=7))             # cached copy 7 h old: fine
    seven = state()["last_ok"]
    assert seven.startswith((t0 + timedelta(hours=7)).strftime("%Y-%m-%dT%H"))
    outcomes.run(now=t0 + timedelta(hours=13))            # 13 h old: not fine
    st = state()
    assert st["last_ok"] == seven and "calendar" in st["last_error"]
    assert outcomes.CALENDAR_MAX_AGE_H == 12


def test_bls_uses_v2_and_the_key_only_when_one_is_set(monkeypatch, sandbox):
    calls = []

    class Resp:
        status_code = 200

        def json(self):
            return {"status": "REQUEST_SUCCEEDED", "Results": {"series": [
                {"seriesID": "X1", "data": [
                    {"year": "2026", "period": "M11", "value": "101.5"},
                    {"year": "2026", "period": "M13", "value": "99"},
                    {"year": "2026", "period": "M10", "value": "-"}]}]}}

    class S:
        def post(self, url, json=None, timeout=None, headers=None):
            calls.append((url, json))
            return Resp()
    monkeypatch.setattr(outcomes, "session", S())
    monkeypatch.setattr(outcomes, "BLS_API_KEY", "")
    assert outcomes.bls_fetch(["X1"], 2025, 2026) == {"X1": {(2026, 11): 101.5}}
    assert calls[0][0] == outcomes.BLS_V1 and "registrationkey" not in calls[0][1]
    monkeypatch.setattr(outcomes, "BLS_API_KEY", "k3y-not-real")
    outcomes.bls_fetch(["X1"], 2025, 2026)
    assert calls[1][0] == outcomes.BLS_V2 and calls[1][1]["registrationkey"] == "k3y-not-real"
    assert "k3y-not-real" not in monitor.scrub("failed body registrationkey k3y-not-real")


def test_bls_refusal_counts_as_not_yet(monkeypatch, sandbox):
    class Resp:
        status_code = 200

        def json(self):
            return {"status": "REQUEST_NOT_PROCESSED", "message": ["daily threshold"]}

    class S:
        def post(self, *a, **kw):
            return Resp()
    monkeypatch.setattr(outcomes, "session", S())
    assert outcomes.bls_fetch(["X1"], 2025, 2026) is None


def test_ff_numbers():
    f = outcomes.ff_number
    assert [f("0.3%"), f("-0.1%"), f("50K"), f("-10K"), f("4.25%"), f(""), f("n/a"), f("1.2M")] == \
        [0.3, -0.1, 50.0, -10.0, 4.25, None, None, 1200.0]


def test_share_class_symbols_are_asked_of_yahoo_in_its_own_spelling(world, monkeypatch):
    monkeypatch.setattr(outcomes, "MY_TICKERS", monitor.parse_symbols(" zzq.b "))
    asked = []

    def rows(t):
        asked.append(t)
        return [{"when": AFTER_CLOSE, "estimate": 1.0, "reported": 1.1}]
    monkeypatch.setattr(outcomes, "earnings_rows", rows)
    world.bars["ZZQ-B"] = stock_bars(100.0, datetime(2026, 12, 14), post=101.0)
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=40))
    assert set(asked) == {"ZZQ-B"}
    assert body_of(monitor_texts()[0]) == (
        outcome("EARNINGS · ZZQ.B | BEAT", "Quarterly result", "EPS         $1.10",
                "Expected    $1.00", "After hours +1.0%"))


def test_parse_symbols_keeps_the_class_separator():
    assert monitor.parse_symbols(" zzq.b, abc ;x-y\nZZQ/C ,, ") == frozenset(
        {"ZZQ.B", "ABC", "X-Y", "ZZQ/C"})
    assert monitor.parse_symbols(None) == frozenset()
    assert outcomes.yahoo_symbol("ZZQ.B") == outcomes.yahoo_symbol("ZZQ/B") == "ZZQ-B"


def test_fed_page_is_read_as_utf8_even_without_a_charset(monkeypatch):
    """Found in the 16 Dec 2026 dry run on the real 9 Dec statement: the Fed
    puts a narrow no-break space after '1/4' and sends no charset, so the
    page was read as Latin-1 and the decision was missed."""
    page = ("<p>The Committee decided to raise the target range for the federal "
            "funds rate by 1/4 percentage point to 4 to 4-1/4 percent.</p>")

    class R:
        status_code = 200
        text = page.encode().decode("latin-1")
        content = page.encode()

    class S:
        def get(self, url, timeout=None, headers=None):
            return R()
    monkeypatch.setattr(outcomes, "session", S())
    got = outcomes._get_text("https://www.federalreserve.gov/x.htm")
    assert outcomes.parse_fed_statement(got) == {
        "action": "Hike", "change": 0.25, "low": 4.0, "high": 4.25}


# ------------------------------------------------ review round 1 (16 Dec 2026)

@pytest.mark.parametrize("bad", [RuntimeError("429"), None], ids=["raises", "empty"])
def test_a_failed_lookup_on_report_day_keeps_the_waiting_report(mine, bad):
    """Review: the daily read replaced the whole list, so a report found
    the day before vanished if that one ticker's lookup failed (Yahoo 429)
    or came back empty on the report day."""
    outcomes.run(now=AFTER_CLOSE - timedelta(hours=30))          # 13 Dec: found
    good = mine.earn["ZZQA"]
    mine.earn["ZZQA"] = bad
    outcomes.run(now=AFTER_CLOSE - timedelta(hours=10))          # 14 Dec 06:00
    cache = outcomes.load_earnings(state())
    assert cache["day"] == "2026-12-14"
    assert [r["t"] for r in cache["reports"]] == ["ZZQA"]
    mine.earn["ZZQA"] = good
    good[0]["reported"] = 0.95
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=40))
    assert len(monitor_texts()) == 1


def test_a_release_the_feed_moved_is_not_sent_at_its_old_time(world):
    """Review: Forex Factory first listing CPI on Thursday, then correcting
    it to Wednesday, left the Thursday key behind and sent CPI twice."""
    wrong = CPI_AT + timedelta(days=1)
    cpi_world(world)
    right = list(world.feed)
    world.feed = [dict(e, date=wrong.astimezone(outcomes.NY).isoformat())
                  if "CPI" in e["title"] and e["country"] == "USD" else e for e in right]
    outcomes.run(now=CPI_AT - timedelta(days=2))
    world.feed = right
    outcomes.run(now=CPI_AT - timedelta(hours=7))
    world.bars["ES=F"] = bars_around(CPI_AT, 7000.0, 6968.5) + bars_around(wrong, 7000.0, 7030.0)
    for at in (CPI_AT, wrong):
        for m in range(15, 80, 5):
            outcomes.run(now=at + timedelta(minutes=m))
    assert len(monitor_texts()) == 1


def test_one_cpi_month_is_never_sent_twice(world):
    cpi_world(world)
    outcomes.run(now=CPI_AT + timedelta(minutes=26))
    st = state()
    later = CPI_AT + timedelta(days=1)
    st["calendar"]["releases"]["CPI|2026-12-11T13:30Z"] = dict(
        st["calendar"]["releases"]["CPI|2026-12-10T13:30Z"], when=outcomes.iso(later))
    monitor.save_json(outcomes.STATE_FILE, st)
    world.bars["ES=F"] += bars_around(later, 7000.0, 7030.0)
    outcomes.run(now=later + timedelta(minutes=26))
    assert len(monitor_texts()) == 1
    assert "CPI|2026-11" in state()["sent"]


def test_a_run_killed_in_the_earnings_part_does_not_resend_an_outcome(world, monkeypatch):
    """Review: state was saved only at the end, so a job killed at its time
    limit during the earnings lookups sent the CPI message again next run."""
    cpi_world(world)
    monkeypatch.setattr(outcomes, "MY_TICKERS", monitor.parse_tickers("ZZQA"))

    def killed(ticker):
        raise KeyboardInterrupt("the job's time limit")
    monkeypatch.setattr(outcomes, "earnings_rows", killed)
    with pytest.raises(KeyboardInterrupt):
        outcomes.run(now=CPI_AT + timedelta(minutes=30))
    monkeypatch.setattr(outcomes, "earnings_rows", lambda t: None)
    outcomes.run(now=CPI_AT + timedelta(minutes=35))
    assert len(monitor_texts()) == 1


def test_earnings_lookups_stop_before_the_job_limit(mine, monkeypatch):
    calls = {"n": 0}
    monkeypatch.setattr(outcomes, "over_budget", lambda: calls["n"] >= 1)
    real = mine.earnings_rows

    def counted(t):
        calls["n"] += 1
        return real(t)
    monkeypatch.setattr(outcomes, "earnings_rows", counted)
    outcomes.run(now=AFTER_CLOSE - timedelta(hours=8))
    assert calls["n"] == 1                                    # stopped, not killed
    cache = outcomes.load_earnings(state())
    assert cache.get("day") != "2026-12-14"                   # read again next run
    assert outcomes.EARNINGS_BUDGET_S <= 5 * 60


def test_bls_is_read_once_per_release_while_the_futures_bars_are_late(world):
    cpi_world(world)
    world.bars["ES=F"] = bars_around(CPI_AT, 7000.0, 7020.0, complete=False)
    for m in (20, 25, 30):
        outcomes.run(now=CPI_AT + timedelta(minutes=m))
    world.bars["ES=F"] = bars_around(CPI_AT, 7000.0, 7020.0)
    outcomes.run(now=CPI_AT + timedelta(minutes=35))
    assert world.calls["bls"] == 1 and len(monitor_texts()) == 1


def test_earnings_leave_no_per_event_trace_in_logs_or_plain_state(mine, capsys):
    outcomes.run(now=AFTER_CLOSE - timedelta(hours=8))
    mine.earn["ZZQA"][0]["reported"] = 0.95
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=40))
    outcomes.run(now=AFTER_CLOSE + timedelta(hours=40))
    out = capsys.readouterr().out
    for phrase in ("result sent", "waiting", "gave up", "lookup(s) failed"):
        assert phrase not in out, phrase
    assert "earnings_gave_up" not in state()


def test_a_weekend_report_is_sent_on_monday_with_the_pre_market_move(mine):
    sat = ny(2026, 12, 19, 8, 0)
    mine.earn = {"ZZQA": [{"when": sat, "estimate": 1.0, "reported": 1.1}]}
    bars = stock_bars(100.0, datetime(2026, 12, 18))
    mon = datetime(2026, 12, 21, 6, 5, tzinfo=outcomes.NY).astimezone(timezone.utc)
    mine.bars["ZZQA"] = bars + [(mon, 102.0)]
    outcomes.run(now=ny(2026, 12, 21, 6, 30))
    assert body_of(monitor_texts()[0]) == (
        outcome("EARNINGS · ZZQA | BEAT", "Quarterly result", "EPS        $1.10",
                "Expected   $1.00", "Pre-market +2.0%"))


def test_a_report_with_no_time_is_measured_from_the_session_it_appears_in(mine):
    """Yahoo gives 00:00 when it does not know the time. The move must not
    be taken from the pre-market of a company that reports after the close."""
    midnight = ny(2026, 12, 14, 0, 0)
    mine.earn = {"ZZQA": [{"when": midnight, "estimate": 0.85, "reported": None}]}
    mine.bars["ZZQA"] = stock_bars(100.0, datetime(2026, 12, 14), post=103.0, pre=90.0,
                                   prev_close=95.0)
    outcomes.run(now=ny(2026, 12, 14, 7, 0))
    assert monitor_texts() == []
    mine.earn["ZZQA"][0]["reported"] = 0.95
    outcomes.run(now=ny(2026, 12, 14, 16, 40))
    assert rows_of(monitor_texts()[0])[-1] == "After hours +3.0%"


def test_fed_feed_date_without_a_zone_is_read_as_utc():
    feed = FED_FEED.replace("Wed, 9 Dec 2026 19:00:00 GMT", "Wed, 9 Dec 2026 19:00:00 -0000")
    assert outcomes.statement_links(feed, FED_AT) == [
        "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm"]


# ------------------------------------------------ review round 2 (16 Dec 2026)

def test_a_report_with_no_time_gets_until_the_next_morning(mine):
    """Review 2: a 00:00 ('time unknown') report gave up at 18:00 that day,
    so an after-close report whose EPS reached Yahoo at 18:15 was lost."""
    midnight = ny(2026, 12, 14, 0, 0)
    mine.earn = {"ZZQA": [{"when": midnight, "estimate": 0.85, "reported": None}]}
    mine.bars["ZZQA"] = stock_bars(100.0, datetime(2026, 12, 14), post=103.0)
    outcomes.run(now=ny(2026, 12, 14, 16, 30))
    mine.earn["ZZQA"][0]["reported"] = 0.95
    outcomes.run(now=ny(2026, 12, 14, 18, 15))
    assert rows_of(monitor_texts()[0])[-1] == "After hours +3.0%"


def test_an_empty_feed_does_not_wipe_the_week(world):
    """Review 2: one empty but valid read ([]) dropped every future release
    until the next read, 6 hours later."""
    cpi_world(world)
    outcomes.run(now=CPI_AT - timedelta(hours=7))
    world.feed = []
    outcomes.run(now=CPI_AT - timedelta(minutes=30))
    assert "CPI|2026-12-10T13:30Z" in state()["calendar"]["releases"]
    outcomes.run(now=CPI_AT + timedelta(minutes=26))
    assert len(monitor_texts()) == 1


def test_a_failing_private_send_logs_nothing(mine, monkeypatch, capsys):
    """Review 2: Telegram's retry lines showed a private send was tried."""
    from conftest import FakeResponse
    mine.earn["ZZQA"][0]["reported"] = 0.95
    monitor.session.script = [FakeResponse(500)] * 3
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=40))
    out = capsys.readouterr().out
    assert "telegram attempt" not in out and "ZZQA" not in out
    assert monitor_texts() == []


def test_the_sealed_earnings_cache_changes_only_when_its_content_does(mine):
    """Re-sealing on every run grew the repo by about 125 MB a year (random
    bytes do not compress). Review 2, 16 Dec 2026."""
    outcomes.run(now=AFTER_CLOSE - timedelta(hours=8))
    a = state()["earnings"]
    outcomes.run(now=AFTER_CLOSE - timedelta(hours=7, minutes=55))
    assert state()["earnings"] == a
    mine.earn["ZZQA"][0]["reported"] = 0.95
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=40))
    b = state()["earnings"]
    assert b != a and len(b) == len(a)


# ------------------------------------------------ review round 3 (16 Dec 2026)

def test_a_no_time_report_first_seen_next_morning_is_measured_after_the_close(mine):
    """Review 3: Yahoo dates it 00:00 Monday, the company reports after
    Monday's close and the EPS reaches Yahoo after the last evening run. On
    Tuesday morning the move must start from Monday's close, not from
    Monday's pre-market (which was before the report)."""
    midnight = ny(2026, 12, 14, 0, 0)
    mine.earn = {"ZZQA": [{"when": midnight, "estimate": 0.85, "reported": None}]}
    bars = stock_bars(100.0, datetime(2026, 12, 14), pre=90.0, prev_close=95.0)
    tue_pre = datetime(2026, 12, 15, 6, 0, tzinfo=outcomes.NY).astimezone(timezone.utc)
    post = datetime(2026, 12, 14, 16, 30, tzinfo=outcomes.NY).astimezone(timezone.utc)
    mine.bars["ZZQA"] = sorted(bars + [(post, 108.0), (tue_pre, 110.0)])
    outcomes.run(now=ny(2026, 12, 14, 19, 55))
    mine.earn["ZZQA"][0]["reported"] = 0.95
    outcomes.run(now=ny(2026, 12, 15, 6, 5))
    assert rows_of(monitor_texts()[0])[-1] == "Pre-market +10.0%"


def test_a_failed_calendar_read_is_retried_after_30_minutes_not_every_run(world):
    """Review 3 note: every 5-minute run asked Forex Factory again while it
    failed, which risks its rate limit (it answered 429 in the dry run)."""
    cpi_world(world)
    outcomes.run(now=CPI_AT - timedelta(hours=10))
    world.feed = None
    outcomes.run(now=CPI_AT - timedelta(hours=3, minutes=55))     # due: tries, fails
    tries = world.calls["feed"]
    outcomes.run(now=CPI_AT - timedelta(hours=3, minutes=50))
    outcomes.run(now=CPI_AT - timedelta(hours=3, minutes=30))
    assert world.calls["feed"] == tries
    outcomes.run(now=CPI_AT - timedelta(hours=3, minutes=24))
    assert world.calls["feed"] == tries + 1
    assert outcomes.CALENDAR_RETRY_MIN == 30


# ------------------------------------------------- the other US figures

# 23 Dec 2026, 08:30 New York (21:30 Singapore): six figures at once.
DATA_AT = ny(2026, 12, 23, 8, 30)
DATA_KEY = "DATA|2026-12-23T13:30Z"
PCE_URL = "https://www.bea.gov/news/2026/personal-income-and-outlays-november-2026"

BEA_FEED_TEXT = f"""<rss version="2.0"><channel>
<pubDate>Wed, 23 Dec 2026 08:30:00 EST</pubDate>
<item name="Personal Income and Outlays">
  <title>Personal Income and Outlays, November 2026</title>
  <link>{PCE_URL}</link>
  <data><main><current><infoDate>November 2026</infoDate>
  <percentChange>+0.3</percentChange></current></main></data>
  <pubDate>Wed, 23 Dec 2026 08:30:00 EST</pubDate></item>
<item name="GDP">
  <title>GDP, (Third Estimate), Industries, Corporate Profits, State GDP, and State Personal Income, 3rd Quarter 2026</title>
  <link>https://www.bea.gov/news/2026/gdp-third-estimate</link>
  <data><main><current><infoDate>Q3 2026</infoDate>
  <percentChange>+4.3</percentChange> <rateChange> </rateChange></current>
  <previous><infoDate>Q2 2026</infoDate><percentChange>+2.2</percentChange></previous>
  </main></data><pubDate>Wed, 23 Dec 2026 08:30:00 EST</pubDate></item>
<item name="GDP by County"><title>GDP by County and Personal Income by County, 2025</title>
  <data><main><current><percentChange>+9.9</percentChange></current></main></data>
  <pubDate>Wed, 23 Dec 2026 08:30:00 EST</pubDate></item>
<item name="Personal Income and Outlays">
  <title>Personal Income and Outlays, October 2026</title>
  <link>https://www.bea.gov/news/2026/personal-income-and-outlays-october-2026</link>
  <pubDate>Wed, 25 Nov 2026 08:30:00 EST</pubDate></item>
</channel></rss>"""

PCE_PAGE = """<p>Excluding food and energy, the PCE price index increased 0.2
percent.</p><table><tr><td>PCE price index</td><td>0.3</td><td>0.1</td></tr>
<tr><td>&nbsp;PCE price index excluding food and energy</td><td>0.3</td>
<td>0.2</td></tr></table><p>For definitions, 3.4 percent</p>"""


def data_world(w):
    w.feed = [ev("Core PCE Price Index m/m", DATA_AT, "0.2%", "0.3%"),
              ev("Final GDP q/q", DATA_AT, "4.3%", "4.3%"),
              ev("Final GDP Price Index q/q", DATA_AT, "1.9%", "1.9%", impact="Medium"),
              ev("Core Durable Goods Orders m/m", DATA_AT, "0.4%", "0.5%", impact="Low"),
              ev("Durable Goods Orders m/m", DATA_AT, "-0.7%", "0.2%", impact="Low"),
              ev("Unemployment Claims", DATA_AT, "190K", "181K", impact="Low"),
              ev("Personal Income m/m", DATA_AT, "0.3%", "0.7%", impact="Low")]
    w.pages = {outcomes.BEA_FEED: BEA_FEED_TEXT, PCE_URL: PCE_PAGE}
    w.yahoo = [("Core PCE Price Index MM", DATA_AT, 0.9),      # the BEA's is used
               ("Core PCE Price Index YY", DATA_AT, 3.4),
               ("Durable Goods", DATA_AT, -1.6),
               ("Durables Ex-Defense MM", DATA_AT, -2.1),
               ("Durables Ex-Transport", DATA_AT, -0.2),
               ("Initial Jobless Clm", DATA_AT, 181.0),
               ("GDP Deflator Final", DATA_AT, 2.0)]
    w.bars["ES=F"] = bars_around(DATA_AT, 7000.0, 7003.5)


def test_several_figures_at_one_time_make_one_message(world):
    data_world(world)
    outcomes.run(now=DATA_AT + timedelta(minutes=26))
    assert [body_of(t) for t in monitor_texts()] == [
        outcome("US DATA | LITTLE REACTION", "Released 21:30 SGT 23 Dec", HEAD,
                "Core PCE     0.2%  0.2% In line",
                "GDP          4.3%  4.3% In line",
                "Claims       181K  190K Stronger",
                "Durables    -1.6% -0.7% Weaker",
                "Ex-transp.  -0.2%  0.4% Weaker",
                "",
                "S&amp;P fut    +0.05% in 15 min")]
    outcomes.run(now=DATA_AT + timedelta(minutes=31))         # sent once only
    assert len(monitor_texts()) == 1 and DATA_KEY in state()["sent"]
    assert state()["actuals"] == {}


def test_a_figure_alone_gets_its_own_title_and_a_real_zero_is_shown(world):
    at = ny(2026, 12, 16, 8, 30)
    world.feed = [ev("Retail Sales m/m", at, "0.2%", "0.3%"),
                  ev("Core Retail Sales m/m", at, "0.4%", "0.6%")]
    world.yahoo = [("Retail Sales MM", at, 0.0), ("Retail Sales Ex-Autos MM", at, 0.0)]
    world.bars["ES=F"] = bars_around(at, 7000.0, 7000.0)
    outcomes.run(now=at + timedelta(minutes=26))
    assert body_of(monitor_texts()[0]) == (
        outcome("RETAIL SALES | LITTLE REACTION", "Released 21:30 SGT 16 Dec", HEAD,
                "Retail       0.0%  0.2% Weaker",
                "Ex-autos     0.0%  0.4% Weaker",
                "",
                "S&amp;P fut    +0.00% in 15 min"))
    assert world.calls["pages"] == 0                  # no BEA figure was listed


def test_a_late_figure_is_waited_for_then_named(world):
    data_world(world)
    world.yahoo = [r for r in world.yahoo if r[0] != "Initial Jobless Clm"]
    outcomes.run(now=DATA_AT + timedelta(minutes=26))
    assert monitor_texts() == []
    outcomes.run(now=DATA_AT + timedelta(minutes=59))
    assert monitor_texts() == []
    outcomes.run(now=DATA_AT + timedelta(minutes=61))
    rows = rows_of(monitor_texts()[0])
    assert "Claims     no figure yet" in rows
    assert fig("GDP", "4.3%", "4.3%", "In line") in rows
    outcomes.run(now=DATA_AT + timedelta(minutes=66))
    assert len(monitor_texts()) == 1


def test_a_late_figure_that_comes_in_time_is_added_to_the_ones_already_read(world):
    data_world(world)
    claims = [r for r in world.yahoo if r[0] == "Initial Jobless Clm"]
    world.yahoo = [r for r in world.yahoo if r not in claims]
    outcomes.run(now=DATA_AT + timedelta(minutes=26))
    assert state()["actuals"][DATA_KEY]["gdp"] == 4.3
    world.pages, world.yahoo = {}, claims              # the other sources went away
    outcomes.run(now=DATA_AT + timedelta(minutes=31))
    rows = rows_of(monitor_texts()[0])
    assert fig("Core PCE", "0.2%", "0.2%", "In line") in rows
    assert fig("Claims", "181K", "190K", "Stronger") in rows
    assert "no figure yet" not in monitor_texts()[0]


def test_no_figure_at_all_gives_up_once_after_three_hours(world):
    data_world(world)
    world.pages, world.yahoo = {}, []
    outcomes.run(now=DATA_AT + timedelta(minutes=120))
    assert monitor_texts() == []
    outcomes.run(now=DATA_AT + timedelta(minutes=181))
    outcomes.run(now=DATA_AT + timedelta(minutes=186))
    assert [body_of(t) for t in monitor_texts()] == [
        outcome("US DATA | NO FIGURE", "Released 21:30 SGT 23 Dec",
                "Status     no official figure 3",
                "           hours after the",
                "           release") + "\n<b>Do:</b> Check forexfactory.com/calendar."]
    assert DATA_KEY in state()["gave_up"]


def test_yahoo_steps_in_when_the_bea_has_no_answer(world):
    data_world(world)
    world.pages = {}
    world.yahoo += [("GDP Final", DATA_AT, 4.3)]
    outcomes.run(now=DATA_AT + timedelta(minutes=26))
    rows = rows_of(monitor_texts()[0])
    assert fig("Core PCE", "0.9%", "0.2%", "Hotter") in rows
    assert fig("GDP", "4.3%", "4.3%", "In line") in rows


def test_yahoo_steps_in_when_the_bls_has_no_answer(world, monkeypatch):
    cpi_world(world)
    world.feed.append(ev("CPI y/y", CPI_AT, "2.9%", "3.0%"))
    monkeypatch.setattr(outcomes, "bls_fetch", lambda *a: None)
    world.yahoo = [("CPI MM, SA", CPI_AT, 0.4), ("Core CPI MM, SA", CPI_AT, None),
                   ("CPI YY, NSA", CPI_AT, 2.8), ("CPI MM, SA", CPI_AT - timedelta(hours=5), 9.9)]
    outcomes.run(now=CPI_AT + timedelta(minutes=26))
    assert monitor_texts() == []                 # the core figure is not in yet
    world.yahoo[1] = ("Core CPI MM, SA", CPI_AT, 0.3)
    outcomes.run(now=CPI_AT + timedelta(minutes=31))
    assert body_of(monitor_texts()[0]) == (
        outcome("CPI | BEARISH", "Consumer prices · 21:30 SGT 10 Dec", HEAD,
                "Headline     0.4%  0.3% Hotter",
                "Core         0.3%  0.3% In line",
                "Yearly       2.8%  2.9% Cooler",
                "",
                "S&amp;P fut    -0.45% in 15 min"))


def test_the_yearly_rate_and_wages_show_only_when_listed(world):
    cpi_world(world)
    world.feed.append(ev("CPI y/y", CPI_AT, "2.9%", "3.0%"))
    world.bls["CUUR0000SA0"] = {(2025, 11): 324.0, (2026, 11): 336.0}
    outcomes.run(now=CPI_AT + timedelta(minutes=26))
    assert fig("Yearly", "3.7%", "2.9%", "Hotter") in rows_of(monitor_texts()[0])
    jobs_world(world)
    world.bls["CES0500000003"] = {(2026, 10): 36.80, (2026, 11): 36.87}
    outcomes.STATE_FILE.unlink()
    outcomes.run(now=JOBS_AT + timedelta(minutes=26))
    assert "Wages" not in monitor_texts()[-1]
    world.feed.append(ev("Average Hourly Earnings m/m", JOBS_AT, "0.3%", "0.2%"))
    outcomes.STATE_FILE.unlink()
    outcomes.run(now=JOBS_AT + timedelta(minutes=26))
    assert fig("Wages", "0.2%", "0.3%", "Cooler") in rows_of(monitor_texts()[-1])


def test_job_openings_come_from_the_bls_two_months_back(world):
    at = ny(2027, 1, 6, 10, 0)
    world.feed = [ev("JOLTS Job Openings", at, "7.65M", "7.66M")]
    world.bls = {"JTS000000000000000JOL": {(2026, 10): 7658.0}}
    world.bars["ES=F"] = bars_around(at, 7000.0, 7000.0)
    outcomes.run(now=at + timedelta(minutes=26))
    assert monitor_texts() == []                       # November is not out yet
    world.bls["JTS000000000000000JOL"][(2026, 11)] = 7421.0
    outcomes.run(now=at + timedelta(minutes=31))
    assert body_of(monitor_texts()[0]) == (
        outcome("JOB OPENINGS | LITTLE REACTION", "Released 23:00 SGT 6 Jan", HEAD,
                "Openings    7.42M 7.65M Weaker",
                "",
                "S&amp;P fut    +0.00% in 15 min"))


def test_only_figures_on_the_monday_list_are_tracked():
    at = ny(2026, 12, 22, 10, 0)
    feed = [ev("CB Consumer Confidence", at, "101.6", impact="Medium"),
            ev("ADP Weekly Employment Change", at, "", impact="Low"),
            ev("FOMC Meeting Minutes", at), ev("Beige Book", at)]
    assert outcomes.releases_from_feed(feed) == {}
    feed = [ev("CB Consumer Confidence", at, "101.6", impact="High")]
    assert [r["kind"] for r in outcomes.releases_from_feed(feed).values()] == ["DATA"]


@pytest.mark.parametrize("part,actual,forecast,line", [
    ("claims", 194.0, "190K", ("Claims", "194K", "190K", "In line")),
    ("claims", 196.0, "190K", ("Claims", "196K", "190K", "Weaker")),
    ("adp", 76.0, "50K", ("ADP jobs", "+76K", "+50K", "Stronger")),
    ("adp", -20.0, "5K", ("ADP jobs", "-20K", "+5K", "Weaker")),
    ("ism_prices", 70.2, "68.0", ("ISM prices", "70.2", "68.0", "Hotter")),
    ("ism_services", 55.8, "56.0", ("ISM serv.", "55.8", "56.0", "Weaker")),
    ("openings", 7690.0, "7.65M", ("Openings", "7.69M", "7.65M", "In line")),
    ("sentiment", 56.4, "", ("Sentiment", "56.4", "n/a")),
])
def test_data_lines(part, actual, forecast, line):
    label, value = outcomes.data_row(part, actual, forecast)
    assert f"{label:<11}{value}" == fig(*line)


def test_every_table_line_fits_the_card_and_keeps_its_columns():
    """32 characters is the card's width; a label over 10 would push the
    figures of the whole table to the right."""
    names = {**outcomes.LABELS}
    assert all(len(x) <= 10 for x in names.values()), names
    wide = [outcomes.figure_row(x, "-10.5%", "-9.9%", "Stronger") for x in names.values()]
    block = monitor._card_body([outcomes.FIGURE_HEAD, *wide]).split("\n")
    assert len(block) == len(wide) + 1 and max(map(len, block)) == 32


def test_a_forecast_too_wide_for_the_table_wraps_the_word_and_loses_nothing():
    row = outcomes.data_row("durable", -9.3, "-10.7%")
    assert monitor._card_body([row]).split("\n") == [
        "Durables    -9.3% -10.7%", "           Stronger"]


def test_no_message_uses_the_short_form_except_fear_and_greed():
    """Kiian, 24 Dec 2026: every CONGRESS alert is a card. Fear & Greed is
    only the shift, by his own wording (16 Dec 2026)."""
    root = Path(outcomes.__file__).parent
    uses = {p.name: p.read_text(encoding="utf-8").count("short_message(")
            for p in root.glob("*.py")}
    assert {k: v for k, v in uses.items() if v} == {"monitor.py": 2}   # def and F&G


def test_every_data_row_has_a_line_and_a_yahoo_name():
    names = {"pce": "Core PCE Price Index MM", "gdp": "GDP 2nd Estimate",
             "retail": "Retail Sales MM", "retail_core": "Retail Sales Ex-Autos MM",
             "ism_factory": "ISM Manufacturing PMI", "ism_prices": "ISM Mfg Prices Paid",
             "ism_services": "ISM N-Mfg PMI", "adp": "ADP National Employment",
             "claims": "Initial Jobless Clm", "durable": "Durable Goods",
             "durable_core": "Durables Ex-Transport", "sentiment": "U Mich Sentiment Final",
             "confidence": "Consumer Confidence", "wage_costs": "Employment Costs",
             "openings": None}
    assert set(names) == set(outcomes.DATA)
    for part, row in outcomes.DATA.items():
        if names[part]:
            assert [p for p, r in outcomes.DATA.items()
                    if r[3] and outcomes.re.fullmatch(r[3], names[part])] == [part]
        assert outcomes.data_row(part, 1.0, "1.0")[0] == row[2]


def test_core_pce_is_the_last_column_of_the_table():
    assert outcomes.parse_core_pce(PCE_PAGE) == 0.2
    down = PCE_PAGE.replace("<td>0.2</td>", "<td>\u22120.1</td>")
    assert outcomes.parse_core_pce(down) == -0.1
    assert outcomes.parse_core_pce("<p>PCE price index 0.3 0.1</p>") is None
    assert outcomes.parse_core_pce(None) is None


def test_a_bea_release_of_another_day_or_site_is_not_read(world):
    data_world(world)
    assert outcomes.bea_actuals({"pce", "gdp"}, DATA_AT) == {"pce": 0.2, "gdp": 4.3}
    assert outcomes.bea_actuals({"pce", "gdp"}, DATA_AT + timedelta(days=36)) == {}
    world.pages["https://example.com/x"] = PCE_PAGE
    world.pages[outcomes.BEA_FEED] = BEA_FEED_TEXT.replace(PCE_URL, "https://example.com/x")
    assert outcomes.bea_actuals({"pce", "gdp"}, DATA_AT) == {"gdp": 4.3}


def test_yahoo_calendar_keeps_a_zero_and_drops_other_countries(monkeypatch):
    import sys
    import types
    columns = [{"label": x} for x in ("Event", "Country Code", "Event Time", "Actual")]
    rows = [["Retail Sales MM", "US", "2026-12-16T13:30:00.000Z", "0"],
            ["Durable Goods *", "US", "2026-12-16T13:30:00.000Z", None],
            ["Retail Sales MM", "MX", "2026-12-16T13:30:00.000Z", "0.4"],
            ["GDP Final", "US", "2026-12-16T13:30:00.000Z", 4.3]]
    asked = []

    class Data:
        def post(self, url, body=None, params=None):
            asked.append([o["operands"] for o in body["query"]["operands"]])
            table = {"columns": columns, "rows": rows}
            return types.SimpleNamespace(json=lambda: {
                "finance": {"result": [{"documents": [table]}]}})

    monkeypatch.setitem(sys.modules, "yfinance", types.ModuleType("yfinance"))
    monkeypatch.setitem(sys.modules, "yfinance.data",
                        types.SimpleNamespace(YfData=Data))
    monkeypatch.setattr(outcomes, "_yf", None)
    at = ny(2026, 12, 16, 8, 30)
    assert outcomes.yahoo_calendar(at) == [
        ("Retail Sales MM", at, 0.0), ("Durable Goods", at, None), ("GDP Final", at, 4.3)]
    assert asked == [[["startdatetime", "2026-12-16"], ["startdatetime", "2026-12-17"],
                      ["country_code", "US"]]]
    monkeypatch.setattr(Data, "post", lambda *a, **k: types.SimpleNamespace(
        json=lambda: {"finance": {"result": None}}))
    assert outcomes.yahoo_calendar(at) == []


def test_a_missing_part_of_cpi_is_waited_for_then_named(world):
    cpi_world(world)
    world.feed.append(ev("CPI y/y", CPI_AT, "2.9%", "3.0%"))     # no BLS row for it
    outcomes.run(now=CPI_AT + timedelta(minutes=26))
    assert monitor_texts() == []
    outcomes.run(now=CPI_AT + timedelta(minutes=61))
    rows = rows_of(monitor_texts()[0])
    assert "Yearly     no figure yet" in rows
    assert fig("Headline", "0.4%", "0.3%", "Hotter") in rows


@pytest.mark.parametrize("day", [(2025, 4, 29), (2025, 5, 6)])   # both had March
def test_job_openings_month_follows_the_release_day(world, day):
    at = ny(*day, 10, 0)
    world.bls = {"JTS000000000000000JOL": {(2025, 2): 7568.0, (2025, 3): 7192.0}}
    assert outcomes.openings_actual(at) == 7192.0
    del world.bls["JTS000000000000000JOL"][(2025, 3)]
    assert outcomes.openings_actual(at) is None                # never the old month


def test_the_market_move_is_told_once_when_cpi_shares_the_minute(world):
    cpi_world(world)
    world.feed.append(ev("Unemployment Claims", CPI_AT, "190K", "181K", impact="Low"))
    world.yahoo = [("Initial Jobless Clm", CPI_AT, 221.0)]
    outcomes.run(now=CPI_AT + timedelta(minutes=26))
    texts = [body_of(t) for t in monitor_texts()]
    assert len(texts) == 2 and "BEARISH" in texts[0]
    assert texts[1] == outcome("JOBLESS CLAIMS", "Released 21:30 SGT 10 Dec", HEAD,
                               "Claims       221K  190K Weaker")


def test_a_corrected_release_time_does_not_send_the_figures_again(world):
    data_world(world)
    outcomes.run(now=DATA_AT + timedelta(minutes=26))
    for e in world.feed:
        e["date"] = (DATA_AT + timedelta(minutes=15)).astimezone(NY).isoformat()
    outcomes.run(now=DATA_AT + timedelta(hours=7))             # the feed is read again
    assert len(monitor_texts()) == 1
    assert "DATA|2026-12-23T13:45Z" in state()["sent"]


def test_a_run_killed_after_a_send_does_not_send_it_again(world, monkeypatch):
    cpi_world(world)
    world.feed.append(ev("Unemployment Claims", CPI_AT, "190K", "181K", impact="Low"))
    monkeypatch.setattr(outcomes, "yahoo_calendar",
                        lambda when: (_ for _ in ()).throw(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        outcomes.run(now=CPI_AT + timedelta(minutes=26))
    assert len(monitor_texts()) == 1 and "CPI|2026-12-10T13:30Z" in state()["sent"]


def test_releases_stop_at_the_time_budget(world, monkeypatch):
    data_world(world)
    monkeypatch.setattr(outcomes, "over_budget", lambda: True)
    outcomes.run(now=DATA_AT + timedelta(minutes=26))
    assert monitor_texts() == [] and world.calls["pages"] == 0
    monkeypatch.setattr(outcomes, "over_budget", lambda: False)
    outcomes.run(now=DATA_AT + timedelta(minutes=31))
    assert len(monitor_texts()) == 1


def test_only_the_missing_figure_is_asked_for_again(world):
    at = ny(2027, 1, 6, 10, 0)
    world.feed = [ev("JOLTS Job Openings", at, "7.65M"), ev("ISM Services PMI", at, "56.0")]
    world.bls = {"JTS000000000000000JOL": {(2026, 11): 7421.0}}
    for minutes in (16, 21, 26):
        outcomes.run(now=at + timedelta(minutes=minutes))
    assert world.calls["bls"] == 1 and world.calls["yahoo"] == 3


def test_a_tentative_item_has_no_release_time_yet():
    day = ny(2026, 12, 23, 0, 0)
    assert outcomes.releases_from_feed([ev("Core PCE Price Index m/m", day, "0.2%"),
                                        ev("CPI m/m", day, "0.2%")]) == {}


def test_a_figure_named_as_missing_is_still_sent_when_it_comes_out_later(world):
    at, later = ny(2027, 1, 6, 10, 0), ny(2027, 1, 6, 17, 0)
    world.feed = [ev("JOLTS Job Openings", at, "7.65M"), ev("ISM Services PMI", at, "56.0")]
    world.yahoo = [("ISM N-Mfg PMI", at, 55.8)]
    outcomes.run(now=at + timedelta(minutes=61))
    assert "Openings   no figure yet" in rows_of(monitor_texts()[0])
    world.feed[0]["date"] = later.isoformat()                  # moved to 17:00
    world.bls = {"JTS000000000000000JOL": {(2026, 11): 7421.0}}
    outcomes.run(now=later + timedelta(minutes=61))
    assert len(monitor_texts()) == 2
    assert fig("Openings", "7.42M", "7.65M", "Weaker") in rows_of(monitor_texts()[1])


def test_a_give_up_message_is_saved_at_once(world, monkeypatch):
    cpi_world(world)
    world.bls = {}
    world.feed.append(ev("Unemployment Claims", CPI_AT + timedelta(minutes=1), "190K"))
    asked = []

    def yahoo(when):
        asked.append(when)
        if len(asked) > 1:
            raise KeyboardInterrupt
        return []
    monkeypatch.setattr(outcomes, "yahoo_calendar", yahoo)
    with pytest.raises(KeyboardInterrupt):
        outcomes.run(now=CPI_AT + timedelta(minutes=182))
    assert len(monitor_texts()) == 1 and "CPI|2026-12-10T13:30Z" in state()["gave_up"]
