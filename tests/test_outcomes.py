"""outcomes.py: event outcomes (Fed, CPI, PPI, jobs) and earnings results."""

import base64
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

import monitor
import outcomes
from conftest import body_of

UTC = timezone.utc
NY = ZoneInfo("America/New_York")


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
        self.calls = {"feed": 0, "bls": 0, "fed": 0, "bars": 0, "earn": 0}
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
                 "earnings_rows"):
        monkeypatch.setattr(outcomes, name, getattr(w, name))
    monkeypatch.setattr(outcomes, "MY_TICKERS", frozenset())
    return w


def state():
    return json.loads(outcomes.STATE_FILE.read_text())


def cpi_world(w, head=(337.476, 338.825), core=(339.900, 340.920),
              forecast=("0.3%", "0.3%"), move=(7000.0, 6968.5)):
    w.feed = [ev("CPI m/m", CPI_AT, forecast[0], "0.2%"),
              ev("Core CPI m/m", CPI_AT, forecast[1], "0.2%"),
              ev("CPI y/y", CPI_AT, "2.9%", "3.0%"),
              ev("Retail Sales m/m", CPI_AT, "0.1%", "0.2%"),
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
        ("FED", ["rate"]), ("JOBS", ["payrolls", "unemployment"]),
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
    assert world.calls == {"feed": 0, "bls": 0, "fed": 0, "bars": 0, "earn": 0}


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
        "<b>CPI</b>\n\n"
        "Headline 0.4% vs 0.3% expected · Hotter\n"
        "Core 0.3% vs 0.3% expected · As expected\n"
        "S&amp;P futures -0.45% in 15 min · Bearish")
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
        "<b>PPI</b>\n\n"
        "Headline -0.1% vs -0.1% expected · As expected\n"
        "Core 0.4% vs 0.2% expected · Hotter\n"
        "S&amp;P futures -0.27% in 15 min · Little reaction")
    assert world.bls_args[0][0] == ("WPSFD4", "WPSFD49104")


def test_cooler_and_missing_forecast(world):
    cpi_world(world, head=(337.476, 337.196), forecast=("0.1%", ""))
    outcomes.run(now=CPI_AT + timedelta(minutes=26))
    msg = body_of(monitor_texts()[0])
    assert "Headline -0.1% vs 0.1% expected · Cooler" in msg
    assert "Core 0.3% · no forecast in the calendar" in msg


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
        "<b>CPI</b>\n\nNo official figure 3 hours after the release.\nCheck bls.gov.")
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
    msg = body_of(monitor_texts()[0])
    assert msg.endswith("S&amp;P futures move not available")
    assert outcomes.MARKET_WAIT_MIN == 60


@pytest.mark.parametrize("after,label", [
    (7021.0, "+0.30% in 15 min · Bullish"), (7020.3, "+0.29% in 15 min · Little reaction"),
    (6979.0, "-0.30% in 15 min · Bearish"), (6979.7, "-0.29% in 15 min · Little reaction"),
])
def test_reaction_labels_use_the_shown_number(world, after, label):
    cpi_world(world, move=(7000.0, after))
    outcomes.run(now=CPI_AT + timedelta(minutes=26))
    assert body_of(monitor_texts()[0]).endswith(label)
    assert (outcomes.BULLISH_PCT, outcomes.BEARISH_PCT) == (0.3, -0.3)


def test_a_late_message_says_when_the_release_was(world):
    cpi_world(world)
    outcomes.run(now=CPI_AT + timedelta(hours=2))
    assert body_of(monitor_texts()[0]).split("\n")[2] == "Released 21:30 SGT 10 Dec"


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
    assert "Headline 0.2% vs 0.2% expected" in body_of(monitor_texts()[0])
    assert world.bls_args[0][1:] == (2026, 2026)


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
        "<b>JOBS</b>\n\n"
        "Payrolls +64K vs +50K expected · Stronger\n"
        "Unemployment 4.6% vs 4.5% expected · Weaker\n"
        "S&amp;P futures +0.12% in 15 min · Little reaction")


def test_payrolls_within_10k_are_as_expected_and_a_fall_is_weaker(world):
    jobs_world(world, payrolls=(159071, 159125), rate=4.4)
    outcomes.run(now=JOBS_AT + timedelta(minutes=26))
    msg = body_of(monitor_texts()[0])
    assert "Payrolls +54K vs +50K expected · As expected" in msg
    assert "Unemployment 4.4% vs 4.5% expected · Stronger" in msg
    assert outcomes.PAYROLLS_IN_LINE_K == 10


def test_negative_payrolls(world):
    jobs_world(world, payrolls=(159215, 159209), forecast=("-10K", "4.5%"))
    outcomes.run(now=JOBS_AT + timedelta(minutes=26))
    assert "Payrolls -6K vs -10K expected · As expected" in body_of(monitor_texts()[0])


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
        "<b>FED RATE</b>\n\n"
        "Hike 0.25% to 4.00-4.25%\n"
        "Expected a hike · As expected\n"
        "S&amp;P futures -0.46% in 15 min · Bearish")
    assert monitor.session.sent[0]["disable_notification"] is False   # buzzes


def test_fed_surprise_and_hold_wording(world):
    fed_world(world, outcomes.parse_fed_statement(STATEMENTS["hold"]),
              forecast="3.75%", previous="4.00%")
    outcomes.run(now=FED_AT + timedelta(minutes=26))
    msg = body_of(monitor_texts()[0])
    assert "Hold at 3.75-4.00%" in msg and "Expected a cut · Surprise" in msg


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
        "<b>EARNINGS · ZZQA</b>\n\n"
        "EPS $0.95 vs $0.85 expected · Beat\n"
        "After hours +4.2%")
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
        "<b>EARNINGS · ZZQA</b>\n\n"
        "EPS -$0.12 vs -$0.15 expected · Beat\n"
        "Pre-market +2.1%")


@pytest.mark.parametrize("reported,word", [(0.80, "Miss"), (0.85, "In line"), (0.855, "In line"),
                                           (0.87, "Beat")])
def test_beat_miss_in_line(mine, reported, word):
    mine.earn["ZZQA"][0]["reported"] = reported
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=40))
    assert f"expected · {word}" in body_of(monitor_texts()[0])


def test_no_after_hours_trade_yet_waits_then_says_so(mine):
    mine.earn["ZZQA"][0]["reported"] = 0.95
    mine.bars["ZZQA"] = stock_bars(100.0, datetime(2026, 12, 14))
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=40))
    assert monitor_texts() == []
    outcomes.run(now=AFTER_CLOSE + timedelta(minutes=91))
    assert body_of(monitor_texts()[0]).endswith("After hours: no trades yet")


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
        "<b>EARNINGS · ZZQ.B</b>\n\nEPS $1.10 vs $1.00 expected · Beat\nAfter hours +1.0%")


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
        "<b>EARNINGS · ZZQA</b>\n\nEPS $1.10 vs $1.00 expected · Beat\nPre-market +2.0%")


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
    assert body_of(monitor_texts()[0]).endswith("After hours +3.0%")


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
    assert body_of(monitor_texts()[0]).endswith("After hours +3.0%")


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
    assert body_of(monitor_texts()[0]).endswith("Pre-market +10.0%")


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
