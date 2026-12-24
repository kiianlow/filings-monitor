"""SEC side of monitor.py: discovery, the queue, Form 4, Form 144, stakes."""

import csv
import json
from datetime import datetime, timedelta, timezone

import pytest

from pathlib import Path

import monitor
from conftest import body_of, flat

ROOT_DIR = Path(__file__).resolve().parent.parent

NOW = datetime.now(timezone.utc)
TODAY = NOW.strftime("%Y-%m-%d")


def atom(entries):
    """entries: list of (form_title, company, cik, accession)."""
    items = "".join(
        f"<entry><title>{form} - {co} ({cik}) (Reporting)</title>"
        f'<link rel="alternate" type="text/html" href="https://www.sec.gov/'
        f'Archives/edgar/data/{int(cik)}/{acc.replace("-", "")}/{acc}-index.htm"/>'
        f"<updated>{TODAY}T16:05:00-05:00</updated></entry>"
        for form, co, cik, acc in entries)
    return ('<?xml version="1.0" encoding="ISO-8859-1"?>'
            f'<feed xmlns="http://www.w3.org/2005/Atom">{items}</feed>')


def acc(n):
    return f"0001234567-26-{n:06d}"


def form4_xml(ticker="ACME", owner="Doe Jane", shares=10000, price=30.0,
              after=40000, code="P", ad="A", planned=False, doc_type="4",
              director=True, officer_title="", date=TODAY, extra_owner=""):
    return f"""<?xml version="1.0"?>
<ownershipDocument>
  <documentType>{doc_type}</documentType>
  <issuer><issuerCik>0000111111</issuerCik><issuerName>Acme Corp</issuerName>
    <issuerTradingSymbol>{ticker}</issuerTradingSymbol></issuer>
  <reportingOwner><reportingOwnerId><rptOwnerName>{owner}</rptOwnerName></reportingOwnerId>
    <reportingOwnerRelationship><isDirector>{1 if director else 0}</isDirector>
      <isOfficer>{1 if officer_title else 0}</isOfficer>
      <officerTitle>{officer_title}</officerTitle></reportingOwnerRelationship>
  </reportingOwner>{extra_owner}
  <aff10b5One>{1 if planned else 0}</aff10b5One>
  <nonDerivativeTable><nonDerivativeTransaction>
    <transactionDate><value>{date}</value></transactionDate>
    <transactionCoding><transactionCode>{code}</transactionCode></transactionCoding>
    <transactionAmounts>
      <transactionShares><value>{shares}</value></transactionShares>
      <transactionPricePerShare><value>{price}</value></transactionPricePerShare>
      <transactionAcquiredDisposedCode><value>{ad}</value></transactionAcquiredDisposedCode>
    </transactionAmounts>
    <postTransactionAmounts><sharesOwnedFollowingTransaction><value>{after}</value>
    </sharesOwnedFollowingTransaction></postTransactionAmounts>
  </nonDerivativeTransaction></nonDerivativeTable>
</ownershipDocument>"""


def item(form="4", n=1, company="Acme Corp", actual=None):
    a = acc(n)
    return {"key": f"{form}|{a}", "form": form, "accession": a,
            "company": company, "cik": "0000111111",
            "link": f"https://www.sec.gov/Archives/edgar/data/111111/{a.replace('-', '')}/{a}-index.htm",
            "filed": TODAY, "actual_form": actual or form}


class Sec:
    """A fake SEC: answers monitor.fetch from a dict of url-suffix -> body."""

    def __init__(self, monkeypatch):
        self.pages = {}
        self.fetched = []
        monkeypatch.setattr(monitor, "fetch", self.fetch)

    def fetch(self, url, tries=3, is_sec=True, extra_headers=None):
        self.fetched.append(url)
        for suffix, body in self.pages.items():
            if url.endswith(suffix) or suffix in url:
                return body() if callable(body) else body
        return None

    def filing(self, it, xml, form_type="4"):
        folder = it["link"][:it["link"].rfind("/")]
        self.pages[f"{folder}/index.json"] = json.dumps({"directory": {"item": [
            {"name": "primary_doc.xml", "type": form_type},
            {"name": "R1.xml"}, {"name": f"{it['accession']}-index.htm"}]}})
        self.pages[f"{folder}/primary_doc.xml"] = xml


@pytest.fixture
def sec(tg, monkeypatch):
    return Sec(monkeypatch)


def alerts_csv():
    with monitor.ALERTS_CSV.open(newline="") as f:
        return list(csv.DictReader(f))


def buys_csv():
    with monitor.BUYS_CSV.open(newline="") as f:
        return list(csv.DictReader(f))


@pytest.fixture(autouse=True)
def listed(sandbox):
    """The filings in these tests are in made-up companies. Since 16 Dec 2026
    only names that matter reach the phone (S&P 500, Nasdaq-100, big foreign
    listings, MY_TICKERS, famous filers), so list the test tickers the way
    the monthly index file would."""
    monitor.save_json(monitor.INDEX_FILE, {
        "sp500": ["ACME", "HEI", "ZZQ.B"], "ndx": ["NDXQ"],
        "updated": NOW.isoformat(timespec="seconds")})


# -------------------------------------------------------------- discovery

def test_title_to_form_handles_edgars_two_naming_styles():
    f = monitor.title_to_form
    assert f("SCHEDULE 13G/A - GoPro, Inc. (0001500435) (Subject)", ["SC 13D", "SC 13G"]) == ("SC 13G", "SCHEDULE 13G/A")
    assert f("SC 13D - X (0000000001)", ["SC 13D", "SC 13G"])[0] == "SC 13D"
    assert f("4 - Doe Jane (0000000002) (Reporting)", ["4"])[0] == "4"
    assert f("3 - Doe Jane (0000000002) (Reporting)", ["4"])[0] is None


def test_feed_url_keeps_the_literal_plus_and_adds_start_only_when_paging():
    first = monitor.feed_url("SCHEDULE+13")
    assert "type=SCHEDULE+13&" in first and "start=" not in first
    assert "count=100&output=atom" in first
    assert "&start=100&" in monitor.feed_url("4", start=100)


def test_discover_queues_new_filings_and_stamps_health(sec):
    sec.pages["type=4&"] = atom([("4", "Doe Jane", "0000000002", acc(1)),
                                 ("4/A", "Roe Rick", "0000000003", acc(2)),
                                 ("3", "Not Watched", "0000000004", acc(3))])
    sec.pages["type=144&"] = atom([("144", "Acme Corp", "0000111111", acc(4))])
    sec.pages["type=SCHEDULE+13&"] = atom(
        [("SCHEDULE 13D/A", "Target Inc", "0000222222", acc(5))])
    queue = monitor.discover({f"4|{acc(2)}"})
    assert [q["key"] for q in queue] == [f"4|{acc(1)}", f"144|{acc(4)}", f"SC 13D|{acc(5)}"]
    assert queue[0]["company"] == "Doe Jane" and queue[0]["cik"] == "0000000002"
    assert queue[2]["actual_form"] == "SCHEDULE 13D/A"
    health = json.loads(monitor.HEALTH_FILE.read_text())
    assert set(health) == {"4", "144", "SC 13D", "SC 13G"}
    # Second pass adds nothing: everything is already queued.
    assert len(monitor.discover({f"4|{acc(2)}"})) == 3


def test_discover_reads_further_pages_when_a_whole_page_is_new(sec, monkeypatch):
    monkeypatch.setattr(monitor, "FEED_COUNT", 3)
    page1 = atom([("4", "A", "0000000001", acc(n)) for n in (9, 8, 7)])
    page2 = atom([("4", "A", "0000000001", acc(n)) for n in (6, 5, 4)])
    page3 = atom([("4", "A", "0000000001", acc(n)) for n in (3, 2, 1)])
    sec.pages = {"type=4&company=&dateb=&owner=include&count": page1,
                 "type=4&company=&dateb=&owner=include&start=3&": page2,
                 "type=4&company=&dateb=&owner=include&start=6&": page3,
                 "type=144&": atom([]), "type=SCHEDULE+13&": atom([]),
                 "type=&company": atom([])}
    queue = monitor.discover({f"4|{acc(5)}"})            # one on page 2 is known
    got = sorted(q["accession"] for q in queue)
    assert got == sorted(acc(n) for n in (9, 8, 7, 6, 4))
    assert not any("start=6" in u for u in sec.fetched)   # stopped at the known one


def test_discover_stops_if_edgar_ignores_paging(sec, monkeypatch):
    monkeypatch.setattr(monitor, "FEED_COUNT", 2)
    same = atom([("4", "A", "0000000001", acc(n)) for n in (2, 1)])
    sec.pages = {"type=4&": same, "type=144&": atom([]),
                 "type=SCHEDULE+13&": atom([]), "type=&company": atom([])}
    assert len(monitor.discover(set())) == 2
    assert sum("type=4&" in u for u in sec.fetched) == 2   # page 1, then one retry


def test_discover_never_reads_more_than_the_page_limit(sec, monkeypatch):
    monkeypatch.setattr(monitor, "FEED_COUNT", 1)
    counter = {"n": 0}

    def fresh_page():
        counter["n"] += 1
        return atom([("4", "A", "0000000001", acc(counter["n"]))])
    sec.pages = {"type=4&": fresh_page, "type=144&": atom([]),
                 "type=SCHEDULE+13&": atom([]), "type=&company": atom([])}
    monitor.discover(set())
    assert counter["n"] == monitor.FEED_MAX_PAGES


def test_discover_ignores_links_that_do_not_point_at_the_sec(sec):
    feed = atom([("4", "Doe Jane", "0000000002", acc(1))]).replace(
        "https://www.sec.gov/", "https://evil.example/")
    sec.pages["type=4&"] = feed
    assert monitor.discover(set()) == []


def test_discover_survives_an_unreachable_or_broken_feed(sec):
    sec.pages["type=144&"] = "<not xml"
    assert monitor.discover(set()) == []
    assert json.loads(monitor.HEALTH_FILE.read_text()) == {}


# ------------------------------------------------------------------ drain

def test_filing_that_fails_to_download_is_retried_then_dropped_and_reported(sec, monkeypatch):
    it = item()
    seen = []
    for expected_tries in (1, 2):
        queue = [dict(it)] if expected_tries == 1 else json.loads(monitor.QUEUE_FILE.read_text())
        monitor.drain(queue, seen)
        left = json.loads(monitor.QUEUE_FILE.read_text())
        assert len(left) == 1 and left[0]["tries"] == expected_tries
        assert seen == []                                # not marked seen yet
    monitor.drain(json.loads(monitor.QUEUE_FILE.read_text()), seen)
    assert json.loads(monitor.QUEUE_FILE.read_text()) == []
    assert json.loads(monitor.SEEN_FILE.read_text()) == [it["key"]]
    errs = json.loads(monitor.ERROR_FILE.read_text())
    assert errs["filings_unreadable"]["count"] == 1 and it["accession"] in errs["filings_unreadable"]["last"]


def test_retried_filing_succeeds_when_the_sec_recovers(sec):
    it = item()
    monitor.drain([dict(it)], [])
    sec.filing(it, form4_xml(shares=10000, price=30, after=40000))
    monitor.drain(json.loads(monitor.QUEUE_FILE.read_text()), [])
    assert len(buys_csv()) == 1
    assert json.loads(monitor.QUEUE_FILE.read_text()) == []


def test_a_crashing_handler_does_not_stop_the_run(sec, monkeypatch):
    def boom(it):
        raise RuntimeError("parser bug")
    monkeypatch.setitem(monitor.HANDLERS, "4", boom)
    a, b = item(n=1), item(n=2)
    monitor.drain([a, b], [])
    assert json.loads(monitor.SEEN_FILE.read_text()) == [a["key"], b["key"]]


def test_drain_stops_at_the_alert_cap_and_keeps_the_rest_queued(sec, monkeypatch):
    monkeypatch.setattr(monitor, "MAX_ALERTS_PER_RUN", 1)
    items = [item(n=n) for n in (1, 2, 3)]
    for it in items:
        sec.filing(it, form4_xml(owner=f"Person {it['accession'][-1]}",
                                 shares=20000, price=30, after=20000))
    monitor.drain(list(items), [])
    assert len(json.loads(monitor.QUEUE_FILE.read_text())) == 2


def test_drain_stops_when_out_of_time_and_keeps_the_rest_queued(sec, monkeypatch):
    items = [item(n=n) for n in (1, 2, 3)]
    for it in items:
        sec.filing(it, form4_xml(owner=f"Person {it['accession'][-1]}",
                                 shares=20000, price=30, after=20000))
    clock = {"calls": 0}

    def over():
        clock["calls"] += 1
        return clock["calls"] > 1                     # time runs out after one filing
    monkeypatch.setattr(monitor, "over_budget", over)
    seen = []
    monitor.drain(list(items), seen)
    assert len(json.loads(monitor.QUEUE_FILE.read_text())) == 2
    assert len(json.loads(monitor.SEEN_FILE.read_text())) == 1


def test_discovery_skips_feeds_when_out_of_time(sec, monkeypatch):
    calls = []
    monkeypatch.setattr(monitor, "over_budget", lambda: True)
    monkeypatch.setattr(monitor, "fetch", lambda *a, **k: calls.append(a) or None)
    monitor.discover(set())
    assert calls == []


# ----------------------------------------------------------------- Form 4

def test_open_market_buy_over_the_thresholds_alerts_at_medium(sec, tg):
    it = item()
    sec.filing(it, form4_xml(shares=10000, price=30.0, after=40000,
                             officer_title="Chief Financial Officer"))
    assert monitor.handle_form4(it) is True
    msg = flat(body_of(tg.texts[0]))
    # title, ticker and priority all live on the first line now
    assert msg.split("\n")[0] == "<b>INSIDER BUY · ACME</b> · MEDIUM"
    for line in ("Person     Doe Jane",
                 "Role       Director, Chief Financial Officer",
                 "Shares     10,000 at $30.00", "Value      $300K",
                 "Holding    +33.3%"):
        assert line in msg, line
    assert f'<a href="{it["link"]}">Open SEC filing</a>' in msg
    row = buys_csv()[0]
    assert (row["ticker"], row["value_usd"], row["holding_change_pct"]) == ("ACME", "300000", "33.3")
    assert alerts_csv()[0]["priority"] == "MEDIUM"


def test_small_buy_is_logged_but_not_pushed(sec, tg):
    it = item()
    sec.filing(it, form4_xml(shares=100, price=30.0, after=40000))
    assert monitor.handle_form4(it) is False
    assert tg.sent == [] and len(buys_csv()) == 1 and alerts_csv() == []


@pytest.mark.parametrize("code,ad", [("S", "D"), ("A", "A"), ("M", "A"), ("P", "D")])
def test_only_open_market_purchases_count(sec, tg, code, ad):
    it = item()
    sec.filing(it, form4_xml(code=code, ad=ad, shares=50000, price=50))
    assert monitor.handle_form4(it) is False
    assert buys_csv() == []


def test_planned_10b5_1_buy_is_low_and_never_pushed(sec, tg):
    it = item()
    sec.filing(it, form4_xml(shares=20000, price=30, after=40000, planned=True))
    monitor.handle_form4(it)
    assert tg.sent == [] and alerts_csv()[0]["priority"] == "LOW"


def test_amendment_is_labelled(sec, tg):
    it = item()
    sec.filing(it, form4_xml(shares=20000, price=30, after=40000, doc_type="4/A"))
    monitor.handle_form4(it)
    assert body_of(tg.texts[0]).startswith("<b>AMENDED INSIDER BUY")


def test_watchlist_name_is_high_whatever_the_size(sec, tg):
    it = item()
    sec.filing(it, form4_xml(owner="Buffett Warren E", shares=10, price=10, after=1000))
    monitor.handle_form4(it)
    msg = body_of(tg.texts[0])
    head = msg.split("\n")[0]
    assert msg.startswith("<b>WATCHLIST BUY") and head.endswith("</b> · HIGH · ★ WATCHLIST")


def test_ten_million_dollar_buy_alerts_despite_small_holding_change(sec, tg):
    it = item()
    sec.filing(it, form4_xml(shares=200000, price=60, after=50_000_000))
    monitor.handle_form4(it)
    assert "</b> · HIGH" in body_of(tg.texts[0]).split("\n")[0]


def test_buy_without_a_ticker_is_never_pushed(sec, tg):
    it = item()
    sec.filing(it, form4_xml(ticker="NONE", shares=20000, price=30, after=40000))
    monitor.handle_form4(it)
    assert tg.sent == [] and alerts_csv()[0]["priority"] == "LOW"


def test_two_share_classes_in_the_ticker_field_use_the_first(sec, tg):
    it = item()
    sec.filing(it, form4_xml(ticker="HEI, HEI.A", shares=20000, price=30, after=40000))
    monitor.handle_form4(it)
    assert buys_csv()[0]["ticker"] == "HEI" and "<b>INSIDER BUY · HEI</b>" in body_of(tg.texts[0])


def test_unknown_holding_is_not_called_a_new_position(sec, tg):
    it = item()
    sec.filing(it, form4_xml(shares=20000, price=30, after=0))
    monitor.handle_form4(it)
    assert "Holding    not disclosed" in body_of(tg.texts[0])
    assert buys_csv()[0]["holding_change_pct"] == ""


def test_first_ever_purchase_is_a_new_position(sec, tg):
    it = item()
    sec.filing(it, form4_xml(shares=20000, price=30, after=20000))
    monitor.handle_form4(it)
    assert "Holding    new position" in body_of(tg.texts[0])
    assert buys_csv()[0]["holding_change_pct"] == "NEW"


def test_market_cap_floor_applies_only_when_a_key_is_set(sec, tg, monkeypatch):
    it = item()
    sec.filing(it, form4_xml(shares=20000, price=30, after=40000))
    monkeypatch.setattr(monitor, "FINNHUB_KEY", "k")
    sec.pages["finnhub.io"] = json.dumps({"marketCapitalization": 120})   # $120M
    assert monitor.handle_form4(it) is False and tg.sent == []
    assert not any("token=" in u or "k" == u for u in sec.fetched)        # key not in URL


# --------------------------------------------------------------- clusters

def buy(sec, n, owner, shares, price, ticker="ACME", after=None, **kw):
    it = item(n=n)
    sec.filing(it, form4_xml(owner=owner, shares=shares, price=price, ticker=ticker,
                             after=after if after is not None else shares * 50, **kw))
    return monitor.handle_form4(it)


def test_cluster_below_the_dollar_floor_stays_quiet_and_keeps_its_cooldown(sec, tg):
    assert buy(sec, 1, "Alpha Ann", 1000, 30) is False          # $30K
    assert buy(sec, 2, "Beta Bob", 1000, 30) is False           # cluster of 2, $60K
    assert tg.sent == []
    assert not monitor.CLUSTER_STATE_FILE.exists()              # cooldown untouched
    assert buy(sec, 3, "Gamma Gil", 7000, 30) is True           # lifts it to $270K
    msg = body_of(tg.texts[0])
    head, sub = msg.split("\n")[:2]
    assert head == "<b>INSIDER CLUSTER · ACME</b> · HIGH" and sub == "Acme Corp · 3 insiders buying"
    assert "Cluster    3 insiders in 14 days" in msg and "Together   $270K" in msg
    assert alerts_csv()[-1]["type"] == "INSIDER_CLUSTER"


def test_cluster_alerts_once_then_again_only_at_five_insiders(sec, tg):
    buy(sec, 1, "A One", 5000, 30)
    assert buy(sec, 2, "B Two", 5000, 30) is True               # $300K, fires
    assert buy(sec, 3, "C Three", 100, 30) is False             # cooldown
    assert buy(sec, 4, "D Four", 100, 30) is False
    assert buy(sec, 5, "E Five", 100, 30) is True               # milestone of 5
    # the buyer count moved from the title to the subtitle
    assert [body_of(t).split("\n")[:2] for t in tg.texts] == [
        ["<b>INSIDER CLUSTER · ACME</b> · HIGH", "Acme Corp · 2 insiders buying"],
        ["<b>INSIDER CLUSTER · ACME</b> · HIGH", "Acme Corp · 5 insiders buying"]]


def test_floor_of_zero_restores_the_old_behaviour(sec, tg, monkeypatch):
    monkeypatch.setattr(monitor, "CLUSTER_MIN_TOTAL", 0)
    buy(sec, 1, "A One", 100, 30)
    assert buy(sec, 2, "B Two", 100, 30) is True


def test_planned_buy_never_opens_a_cluster(sec, tg):
    buy(sec, 1, "A One", 5000, 30)
    assert buy(sec, 2, "B Two", 5000, 30, planned=True) is False
    assert not monitor.CLUSTER_STATE_FILE.exists()


def test_cluster_dropped_by_the_market_cap_floor_does_not_start_the_cooldown(sec, tg, monkeypatch):
    monkeypatch.setattr(monitor, "FINNHUB_KEY", "k")
    sec.pages["finnhub.io"] = json.dumps({"marketCapitalization": 120})
    buy(sec, 1, "A One", 5000, 30)
    assert buy(sec, 2, "B Two", 5000, 30) is False
    assert not monitor.CLUSTER_STATE_FILE.exists()


def test_same_person_buying_twice_is_not_a_cluster(sec, tg):
    buy(sec, 1, "A One", 5000, 30)
    assert buy(sec, 2, "A One", 5000, 30) is False


# --------------------------------------------------------------- Form 144

def form144(value, cik="0000111111", person="Doe Jane"):
    return f"""<edgarSubmission><issuerInfo><issuerCik>{cik}</issuerCik>
      <issuerName>Acme Corp</issuerName>
      <nameOfPersonForWhoseAccountTheSecuritiesAreToBeSold>{person}</nameOfPersonForWhoseAccountTheSecuritiesAreToBeSold>
      </issuerInfo><securitiesInformation><unitsToBeSold>500000</unitsToBeSold>
      <aggregateMarketValue>{value}</aggregateMarketValue>
      <approxSaleDate>11/20/2026</approxSaleDate><brokerName>Big Broker LLC</brokerName>
      </securitiesInformation></edgarSubmission>"""


def test_large_proposed_sale_alerts_with_the_ticker_found_from_the_cik(sec, tg):
    monitor.save_json(monitor.SEC_COMPANIES_FILE, [["111111", "ACME", "Acme Corp"]])
    monitor.save_json(monitor.SCHEDULE_FILE, {"sec_companies": NOW.isoformat()})
    it = item(form="144")
    sec.filing(it, form144(150_000_000), form_type="144")
    assert monitor.handle_form144(it) is True
    msg = body_of(tg.texts[0])
    head, sub = msg.split("\n")[:2]
    assert head.startswith("<b>SELL NOTICE · ACME</b>") and "Form 144" in sub
    assert "Value      $150.00M" in msg
    assert "Filed BEFORE the sale happens." in msg


def test_small_or_tickerless_proposed_sale_is_csv_only(sec, tg):
    monitor.save_json(monitor.SEC_COMPANIES_FILE, [["111111", "ACME", "Acme Corp"]])
    monitor.save_json(monitor.SCHEDULE_FILE, {"sec_companies": NOW.isoformat()})
    a, b = item(form="144", n=1), item(form="144", n=2)
    sec.filing(a, form144(5_000_000), form_type="144")
    sec.filing(b, form144(190_000_000, cik="0000999999"), form_type="144")
    monitor.handle_form144(a)
    monitor.handle_form144(b)
    assert tg.sent == []
    assert [r["priority"] for r in alerts_csv()] == ["LOW", "LOW"]


# ------------------------------------------------------------------ stakes

def stake_page(filer):
    return (f'<html><div>Filed by</div><span class="companyName">{filer} '
            f'(Filed by)</span></html>')


def test_watchlist_stake_alerts_high_with_the_stake_size(sec, tg):
    it = item(form="SC 13D", company="Target Inc", actual="SCHEDULE 13D")
    folder = it["link"][:it["link"].rfind("/")]
    sec.pages[it["link"]] = stake_page("Pershing Square Capital Management, L.P.")
    sec.pages[f"{folder}/index.json"] = json.dumps({"directory": {"item": [{"name": "sc13d.htm"}]}})
    sec.pages[f"{folder}/sc13d.htm"] = "<p>Percent of class represented by amount in row (11): 9.9%</p>"
    assert monitor.handle_stake(it) is True
    msg = body_of(tg.texts[0])
    head, sub = msg.split("\n")[:2]
    assert msg.startswith("<b>WATCHLIST STAKE") and "Stake      9.9% of class" in msg
    # "(activist)" became the subtitle's "13D, activist"
    assert sub.endswith("13D, activist") and "★ WATCHLIST" in head
    # the note fits the form (24 Dec 2026): it used to call every stake passive
    assert "<i>A 13D filer may push the company for changes.</i>" in msg


def test_a_passive_watchlist_stake_gets_the_passive_note(sec, tg):
    it = item(form="SC 13G", company="Target Inc", actual="SCHEDULE 13G")
    folder = it["link"][:it["link"].rfind("/")]
    sec.pages[it["link"]] = stake_page("Pershing Square Capital Management, L.P.")
    sec.pages[f"{folder}/index.json"] = json.dumps({"directory": {"item": [{"name": "sc13g.htm"}]}})
    sec.pages[f"{folder}/sc13g.htm"] = "<p>Percent of class represented by amount in row (11): 6.1%</p>"
    assert monitor.handle_stake(it) is True
    msg = body_of(tg.texts[0])
    assert msg.split("\n")[1].endswith("13G, passive")
    assert "holds the stake passively" in msg and "13D" not in msg


def test_first_time_stake_by_an_unknown_holder_is_logged_not_pushed(sec, tg):
    it = item(form="SC 13G", company="GoPro, Inc.", actual="SCHEDULE 13G")
    sec.pages[it["link"]] = stake_page("Quiet Holder Partners")
    assert monitor.handle_stake(it) is False
    assert tg.sent == []
    row = alerts_csv()[0]
    assert (row["type"], row["priority"]) == ("STAKE_13G", "LOW")
    assert "Quiet Holder Partners (not on watchlist)" in row["headline"]


def test_amendments_and_institutions_leave_no_row(sec, tg):
    a = item(form="SC 13G", n=1, actual="SCHEDULE 13G/A")
    b = item(form="SC 13G", n=2, actual="SCHEDULE 13G")
    sec.pages[a["link"]] = stake_page("Quiet Holder Partners")
    sec.pages[b["link"]] = stake_page("The Vanguard Group")
    assert monitor.handle_stake(a) is False and monitor.handle_stake(b) is False
    assert alerts_csv() == [] and tg.sent == []


def test_stake_page_that_will_not_load_is_retried_not_dropped(sec):
    with pytest.raises(monitor.FetchFailed):
        monitor.handle_stake(item(form="SC 13G"))


def test_parse_stake():
    assert monitor.parse_stake("<td>Percent of class represented: </td><td>8.5 %</td>") == 8.5
    assert monitor.parse_stake("holds 3.25% and later 6.75% of shares") == 6.75
    assert monitor.parse_stake("") == 0.0


# ----------------------------------------------------------------- tickers

@pytest.mark.parametrize("raw,want", [
    ("nvda", "NVDA"), (" HEI, HEI.A ", "HEI"), ("LEN, LEN.B", "LEN"),
    ("NYSE:FLG", "FLG"), ("BRK/B", "BRK/B"), ("BF.B", "BF.B"),
    ("N/A", ""), ("N.A.", ""), ("[NONE]", ""), ("none", ""), ("", ""), (None, ""),
    ("--", ""), ("TBD", ""),
])
def test_clean_ticker(raw, want):
    assert monitor.clean_ticker(raw) == want


def test_watchlist_matches_whole_names_only():
    assert monitor.is_notable("Buffett Warren E")
    assert monitor.is_notable("BERKSHIRE HATHAWAY INC")
    assert monitor.is_notable("Bill & Melinda Gates Foundation Trust")
    assert not monitor.is_notable("Edell Michael")           # contains "dell michael"
    assert not monitor.is_notable("Huang Jen-Chau")
    assert monitor.notable_in_text("<b>Filed by</b> Icahn Carl C") == "icahn"
    assert monitor.notable_in_text("1 Walton Street, Koch Road") == ""


def test_tepper_means_david_tepper_only():
    """16 Dec 2026: the bare surname "tepper" (meant for David Tepper of
    Appaloosa) also matched "Goldman Tepper Leslie", an insider at another
    company, and sent her $14K and $0 buys at HIGH."""
    assert not monitor.is_notable("Goldman Tepper Leslie")
    assert monitor.is_notable("Tepper David A")
    assert monitor.is_notable("David Tepper")
    assert monitor.is_notable("Appaloosa LP")
    assert monitor.notable_in_text("Reporting owner: Goldman Tepper Leslie") == ""


def test_name_to_ticker_is_exact_and_drops_ambiguous_names(sandbox):
    monitor.save_json(monitor.SEC_COMPANIES_FILE, [
        ["1", "BKNG", "Booking Holdings Inc."], ["2", "GOOGL", "Alphabet Inc."],
        ["2", "GOOG", "Alphabet Inc."], ["3", "AAA", "Brown Corp"],
        ["4", "BBB", "Brown Inc"]])
    assert monitor.name_to_ticker("BOOKING HLDGS INC") == "BKNG"
    assert monitor.name_to_ticker("Alphabet Inc Class A") == "GOOGL"     # same company, first listing
    assert monitor.name_to_ticker("Brown") == ""                         # two companies share it
    assert monitor.name_to_ticker("Brown-Forman") == ""                  # never guessed
    assert monitor.ticker_for_cik("0000000001") == "BKNG"
    assert monitor.ticker_for_cik("not a number") == ""


def test_company_list_refresh_clock_restarts_only_after_a_good_download(sandbox, monkeypatch):
    monitor.save_json(monitor.SEC_COMPANIES_FILE, [["1", "OLD", "Old Co"]])
    monkeypatch.setattr(monitor, "fetch", lambda *a, **k: None)          # SEC down
    assert monitor.load_sec_companies() == [["1", "OLD", "Old Co"]]
    assert "sec_companies" not in monitor.load_json(monitor.SCHEDULE_FILE, {})
    monkeypatch.setattr(monitor, "_sec_rows", None)
    monkeypatch.setattr(monitor, "fetch", lambda *a, **k: json.dumps(
        {"0": {"cik_str": 7, "ticker": "new", "title": "New Co"}}))
    assert monitor.load_sec_companies() == [["7", "NEW", "New Co"]]
    assert "sec_companies" in monitor.load_json(monitor.SCHEDULE_FILE, {})


# ------------------------------------------- names that matter (16 Dec 2026)

def companies(*rows):
    monitor.save_json(monitor.SEC_COMPANIES_FILE, [list(r) for r in rows])
    monitor.save_json(monitor.SCHEDULE_FILE, {"sec_companies": NOW.isoformat()})


def test_buy_in_a_name_nobody_follows_is_logged_low_not_pushed(sec, tg):
    """Kiian, 16 Dec 2026: only names people care about. A buy that clears
    every size rule in a stock outside the lists is kept for the record."""
    it = item()
    sec.filing(it, form4_xml(ticker="ZZQX", shares=10000, price=30.0, after=40000))
    assert monitor.handle_form4(it) is False
    assert tg.sent == []
    row = alerts_csv()[0]
    assert (row["type"], row["ticker"], row["priority"]) == ("INSIDER_BUY", "ZZQX", "LOW")
    assert len(buys_csv()) == 1


def test_buy_in_a_nasdaq_100_name_alerts(sec, tg):
    it = item()
    sec.filing(it, form4_xml(ticker="NDXQ", shares=10000, price=30.0, after=40000))
    assert monitor.handle_form4(it) is True
    assert body_of(tg.texts[0]).startswith("<b>INSIDER BUY · NDXQ</b> · MEDIUM")


def test_big_foreign_listings_count_as_names_that_matter(sec, tg, monkeypatch):
    assert len(monitor.FOREIGN_NAMES) >= 40
    assert all(not (len(s) == 5 and s[-1] in "YF") for s in monitor.FOREIGN_NAMES)  # no OTC
    monkeypatch.setattr(monitor, "FOREIGN_NAMES", monitor.FOREIGN_NAMES + ("ZZQF",))
    it = item()
    sec.filing(it, form4_xml(ticker="ZZQF", shares=10000, price=30.0, after=40000))
    assert monitor.handle_form4(it) is True


def test_famous_filer_alerts_in_any_company(sec, tg):
    it = item()
    sec.filing(it, form4_xml(ticker="ZZQX", owner="Buffett Warren E", shares=10,
                             price=10, after=1000))
    assert monitor.handle_form4(it) is True
    assert body_of(tg.texts[0]).startswith("<b>WATCHLIST BUY · ZZQX</b> · HIGH")


def test_size_rules_still_apply_inside_the_lists(sec, tg):
    it = item()
    sec.filing(it, form4_xml(ticker="ACME", shares=100, price=30.0, after=40000))
    assert monitor.handle_form4(it) is False and tg.sent == []


def test_share_class_spellings_match_the_index_list(sec, tg):
    for n, raw in enumerate(("ZZQ/B", "ZZQ-B", "ZZQB"), start=1):
        it = item(n=n)
        sec.filing(it, form4_xml(ticker=raw, owner=f"Owner {n}", shares=10000,
                                 price=30.0, after=40000))
        assert monitor.handle_form4(it) is True, raw


def test_cluster_in_an_unlisted_name_is_logged_low_and_starts_no_cooldown(sec, tg):
    buy(sec, 1, "Alpha A", 10000, 30, ticker="ZZQX", after=50000)
    buy(sec, 2, "Beta B", 10000, 30, ticker="ZZQX", after=50000)
    assert tg.sent == []
    assert [(r["type"], r["priority"]) for r in alerts_csv()] == [
        ("INSIDER_BUY", "LOW"), ("INSIDER_CLUSTER", "LOW")]
    assert "ZZQX" not in monitor.load_json(monitor.CLUSTER_STATE_FILE, {})


def test_my_tickers_name_alerts_but_the_public_log_does_not_reveal_it(sec, tg, monkeypatch):
    """MY_TICKERS (a secret) holds Kiian's holdings and watchlist. The repo
    and its data/ files are public, so an alert sent only because a stock
    is on his list is written to alerts.csv at LOW, exactly like a name
    that was filtered out."""
    monkeypatch.setattr(monitor, "MY_TICKERS", monitor.parse_tickers("zzqx, qqzz"))
    it = item()
    sec.filing(it, form4_xml(ticker="ZZQX", shares=10000, price=30.0, after=40000))
    assert monitor.handle_form4(it) is True
    assert body_of(tg.texts[0]).startswith("<b>INSIDER BUY · ZZQX</b> · MEDIUM")
    assert alerts_csv()[0]["priority"] == "LOW"
    # A listed name keeps its real priority in the log.
    it2 = item(n=2)
    sec.filing(it2, form4_xml(ticker="ACME", shares=10000, price=30.0, after=40000))
    monitor.handle_form4(it2)
    assert alerts_csv()[1]["priority"] == "MEDIUM"


def test_parse_tickers():
    p = monitor.parse_tickers
    assert p(" zzqx, brk.b ,,  ABC-D ;QQ/Z\nXYZ ") == frozenset(
        {"ZZQX", "BRKB", "ABCD", "QQZ", "XYZ"})
    assert p("") == frozenset() and p(None) == frozenset()


def test_proposed_sale_needs_100_million_in_a_name_that_matters(sec, tg):
    """Kiian, 16 Dec 2026: proposed sales only at $100M and up, in the
    names that matter. Was $25M in any company."""
    companies(["111111", "ACME", "Acme Corp"], ["222222", "ZZQX", "Zzqx Inc"])
    cases = [(99_900_000, "0000111111", "Doe Jane", "LOW"),
             (100_000_000, "0000111111", "Doe Jane", "MEDIUM"),
             (500_000_000, "0000222222", "Doe Jane", "LOW"),
             (150_000_000, "0000222222", "Bezos Jeffrey P", "MEDIUM")]
    for n, (value, cik, person, _) in enumerate(cases, start=1):
        it = item(form="144", n=n)
        sec.filing(it, form144(value, cik=cik, person=person), form_type="144")
        monitor.handle_form144(it)
    assert [r["priority"] for r in alerts_csv()] == [c[3] for c in cases]
    assert len(tg.sent) == 2
    assert monitor.FORM144_MIN_VALUE == 100_000_000


def test_proposed_sale_in_a_my_tickers_name_is_sent_but_logged_low(sec, tg, monkeypatch):
    monkeypatch.setattr(monitor, "MY_TICKERS", monitor.parse_tickers("ZZQX"))
    companies(["222222", "ZZQX", "Zzqx Inc"])
    it = item(form="144")
    sec.filing(it, form144(150_000_000, cik="0000222222"), form_type="144")
    assert monitor.handle_form144(it) is True
    assert alerts_csv()[0]["priority"] == "LOW"


# ------------------------------------------------------- index member lists

WIKI_SP500 = """<html><table class="wikitable sortable" id="constituents">
<tbody><tr><th>Symbol</th><th>Security</th><th>GICS Sector</th></tr>
<tr><td id="a"><a href="https://www.nyse.com/quote/XNYS:MMM">MMM</a></td><td>3M</td><td>Industrials</td></tr>
<tr><td><a href="x">ZZQ.B</a></td><td>Zzq Class B</td><td>Financials</td></tr>
<tr><td><a href="y">ZZQA</a>
</td><td>Zzqa &amp; Co</td><td>Tech</td></tr>
</tbody></table><table id="changes"><tr><td>OLDX</td></tr></table></html>"""

NDX_JSON = {"data": {"data": {"rows": [{"symbol": "ZZQA"}, {"symbol": "ZZQB"},
                                       {"symbol": "ZZQC"}]}}}


def test_sp500_list_is_read_from_the_wikipedia_table():
    assert monitor.parse_sp500(WIKI_SP500) == ["MMM", "ZZQ.B", "ZZQA"]
    assert monitor.parse_sp500("<html>no table</html>") == []


def test_nasdaq_100_list_is_read_from_nasdaqs_own_list():
    assert monitor.parse_ndx(NDX_JSON) == ["ZZQA", "ZZQB", "ZZQC"]
    assert monitor.parse_ndx({"data": None}) == [] and monitor.parse_ndx("junk") == []


def test_until_the_first_refresh_the_seed_lists_in_code_are_used(sandbox):
    monitor.INDEX_FILE.unlink(missing_ok=True)
    names = monitor.public_names()
    assert len(monitor.SP500_SEED) >= monitor.SP500_MIN
    assert len(monitor.NDX_SEED) >= monitor.NDX_MIN
    assert monitor.ticker_key(monitor.SP500_SEED[0]) in names
    assert monitor.ticker_key(monitor.NDX_SEED[-1]) in names


@pytest.fixture
def index_sources(sandbox, monkeypatch):
    world = {"sp": [f"S{i:03d}" for i in range(monitor.SP500_MIN)],
             "ndx": [f"N{i:02d}" for i in range(monitor.NDX_MIN)], "calls": 0}

    def sp():
        world["calls"] += 1
        return world["sp"]

    def ndx():
        world["calls"] += 1
        return world["ndx"]
    monkeypatch.setattr(monitor, "fetch_sp500", sp)
    monkeypatch.setattr(monitor, "fetch_ndx", ndx)
    monitor.INDEX_FILE.unlink(missing_ok=True)
    return world


def test_index_refresh_saves_both_lists_then_waits_a_month(index_sources):
    assert monitor.refresh_index_members() is True
    saved = json.loads(monitor.INDEX_FILE.read_text())
    assert saved["sp500"][0] == "S000" and saved["ndx"][0] == "N00"
    calls = index_sources["calls"]
    assert monitor.refresh_index_members() is False           # not due
    assert index_sources["calls"] == calls
    assert monitor.INDEX_REFRESH_DAYS == 30


def test_a_failed_or_short_refresh_keeps_the_last_list_and_is_reported(index_sources):
    monitor.refresh_index_members()
    good = monitor.INDEX_FILE.read_text()
    sched = monitor.load_json(monitor.SCHEDULE_FILE, {})
    sched.pop("index_members", None)
    sched.pop("index_members_try", None)
    monitor.save_json(monitor.SCHEDULE_FILE, sched)
    index_sources["sp"] = None                                 # Wikipedia down
    index_sources["ndx"] = ["ONLY", "THREE", "ROWS"]           # a broken page
    monitor.refresh_index_members()
    assert monitor.INDEX_FILE.read_text() == good
    errs = json.loads(monitor.ERROR_FILE.read_text())
    assert errs["index_members"]["count"] == 1
    # Not retried on every 5-minute run: at most every few hours.
    calls = index_sources["calls"]
    monitor.refresh_index_members()
    assert index_sources["calls"] == calls


def test_one_list_refreshing_does_not_wait_for_the_other(index_sources):
    index_sources["ndx"] = None
    monitor.refresh_index_members()
    saved = json.loads(monitor.INDEX_FILE.read_text())
    assert saved["sp500"][0] == "S000"
    assert saved["ndx"] == list(monitor.NDX_SEED)               # kept from the seed
    assert "index_members" in json.loads(monitor.ERROR_FILE.read_text())


# ------------------------------------------- why it matters (16 Dec 2026)

@pytest.fixture
def quotes(sec, monkeypatch):
    """52-week figures by ticker: (previous close, 52-week high)."""
    book = {"calls": []}

    def fake(ticker, quiet=False):
        book["calls"].append(ticker)
        return book.get(ticker)
    monkeypatch.setattr(monitor, "fetch_quote", fake)
    return book


def old_buy(days_ago, ticker="OTHR", value=50_000, accession="0000000000-26-000001"):
    """A row in buys.csv from `days_ago` days back."""
    when = datetime.now(timezone.utc) - timedelta(days=days_ago)
    monitor.append_csv(monitor.BUYS_CSV, [
        when.isoformat(timespec="seconds"), when.strftime("%Y-%m-%d"), ticker,
        "Some Co", "Someone", "Director", 1000, "50.00", value, "5.0", accession])


def why_of(text):
    lines = [ln for ln in body_of(text).split("\n") if ln.startswith("<b>Why:</b>")]
    return lines[0][len("<b>Why:</b> "):] if lines else ""


def test_first_insider_buy_in_months_is_said(sec, tg, quotes):
    old_buy(150)                         # history reaches back 150 days
    it = item()
    sec.filing(it, form4_xml(shares=10000, price=30.0, after=40000))
    monitor.handle_form4(it)
    assert why_of(tg.texts[0]) == "First insider buy here in 5 months."


def test_biggest_insider_buy_in_months_is_said(sec, tg, quotes):
    old_buy(150)
    old_buy(40, ticker="ACME", value=100_000)
    it = item()
    sec.filing(it, form4_xml(shares=10000, price=30.0, after=40000))     # $300K
    monitor.handle_form4(it)
    assert why_of(tg.texts[0]) == "Biggest insider buy here in 5 months."


def test_a_smaller_buy_than_recent_ones_has_nothing_to_say(sec, tg, quotes):
    old_buy(150)
    old_buy(40, ticker="ACME", value=1_000_000)
    it = item()
    sec.filing(it, form4_xml(shares=10000, price=30.0, after=40000))
    monitor.handle_form4(it)
    assert why_of(tg.texts[0]) == "" and "Why" not in tg.texts[0]


def test_history_claims_never_reach_past_six_months_or_the_data(sec, tg, quotes):
    old_buy(400)                         # older than the window: ignored
    old_buy(300, ticker="ACME", value=5_000_000)
    it = item()
    sec.filing(it, form4_xml(shares=10000, price=30.0, after=40000))
    monitor.handle_form4(it)
    assert why_of(tg.texts[0]) == "First insider buy here in 6 months."
    assert monitor.WHY_LOOKBACK_DAYS == 180


def test_too_little_history_says_nothing_about_firsts(sec, tg, quotes):
    old_buy(20)                          # the log only covers 20 days
    it = item()
    sec.filing(it, form4_xml(shares=10000, price=30.0, after=40000))
    monitor.handle_form4(it)
    assert why_of(tg.texts[0]) == ""


def test_stock_far_below_its_52_week_high_is_said(sec, tg, quotes):
    quotes["ACME"] = (59.6, 100.0)
    it = item()
    sec.filing(it, form4_xml(shares=10000, price=30.0, after=40000))
    monitor.handle_form4(it)
    assert why_of(tg.texts[0]) == "Stock 40% below its 52-week high."
    assert monitor.WHY_DRAWDOWN_PCT == 30


def test_both_reasons_share_one_line(sec, tg, quotes):
    old_buy(150)
    quotes["ACME"] = (65.0, 100.0)
    it = item()
    sec.filing(it, form4_xml(shares=10000, price=30.0, after=40000))
    monitor.handle_form4(it)
    assert why_of(tg.texts[0]) == ("First insider buy here in 5 months. "
                                   "Stock 35% below its 52-week high.")


def test_a_small_drop_or_no_quote_adds_nothing_and_still_alerts(sec, tg, quotes):
    quotes["ACME"] = (70.5, 100.0)                       # 29.5% below: under 30
    a, b = item(n=1), item(n=2)
    sec.filing(a, form4_xml(shares=10000, price=30.0, after=40000))
    sec.filing(b, form4_xml(ticker="NDXQ", owner="Roe Rick", shares=10000,
                            price=30.0, after=40000))
    assert monitor.handle_form4(a) is True and monitor.handle_form4(b) is True
    assert why_of(tg.texts[0]) == "" and why_of(tg.texts[1]) == ""


def test_alerts_that_stay_off_the_phone_never_look_up_a_quote(sec, tg, quotes):
    it = item()
    sec.filing(it, form4_xml(ticker="ZZQX", shares=10000, price=30.0, after=40000))
    monitor.handle_form4(it)
    small = item(n=2)
    sec.filing(small, form4_xml(shares=10000, price=30.0, after=40000, planned=True))
    monitor.handle_form4(small)
    assert quotes["calls"] == []


def test_why_line_sits_between_the_block_and_the_note(sec, tg, quotes):
    old_buy(150)
    it = item()
    sec.filing(it, form4_xml(shares=10000, price=30.0, after=40000))
    monitor.handle_form4(it)
    lines = body_of(tg.texts[0]).split("\n")
    i = next(n for n, ln in enumerate(lines) if ln.startswith("<b>Why:</b>"))
    assert lines[i - 1].endswith("</code></pre>") and lines[i + 1].startswith("<i>")


NASDAQ_SUMMARY = {"data": {"summaryData": {
    "PreviousClose": {"label": "Previous Close", "value": "$1,123.62"},
    "FiftTwoWeekHighLow": {"label": "52 Week High/Low", "value": "$2,243.37/$123.54"}}}}


def test_quote_is_read_from_nasdaqs_summary(monkeypatch):
    assert monitor.parse_quote(NASDAQ_SUMMARY) == (1123.62, 2243.37)
    assert monitor.parse_quote({"data": None}) is None
    assert monitor.parse_quote({"data": {"summaryData": {
        "PreviousClose": {"value": "N/A"},
        "FiftTwoWeekHighLow": {"value": "N/A"}}}}) is None

    from conftest import FakeResponse
    seen = []

    class Session:
        def get(self, url, timeout=None, headers=None, **kw):
            seen.append((url, headers))
            return FakeResponse(200, json_data=NASDAQ_SUMMARY)
    monkeypatch.setattr(monitor, "session", Session())
    assert monitor.fetch_quote("BRK/B") == (1123.62, 2243.37)
    url, headers = seen[0]
    assert url.startswith("https://api.nasdaq.com/api/quote/BRK.B/summary")
    assert "SEC" not in str(headers) and "example" not in str(headers)

    class Broken:
        def get(self, *a, **kw):
            raise monitor.requests.ConnectionError("down")
    monkeypatch.setattr(monitor, "session", Broken())
    assert monitor.fetch_quote("ACME") is None


# ------------------- review round 1 (16 Dec 2026): MY_TICKERS stays private

def _cluster(sec, ticker, base):
    for n, who in enumerate(["Alpha Ann", "Beta Bob", "Gamma Gil", "Delta Dan"], 1):
        buy(sec, base + n, who, 10000, 30, ticker=ticker)
    return [(r["type"], r["priority"]) for r in alerts_csv() if r["ticker"] == ticker]


def test_a_my_tickers_cluster_leaves_the_same_public_trace_as_an_unlisted_one(sec, tg, monkeypatch):
    """Review 16 Dec 2026: the cluster cooldown wrote the private ticker to
    the public state/cluster_alerts.json, and the CSV went quiet during the
    cooldown, which an unlisted name never does."""
    monkeypatch.setattr(monitor, "MY_TICKERS", monitor.parse_tickers("ZZQX"))
    private = _cluster(sec, "ZZQX", 0)
    unlisted = _cluster(sec, "ZZQY", 10)
    assert private == unlisted
    st = monitor.CLUSTER_STATE_FILE.read_text() if monitor.CLUSTER_STATE_FILE.exists() else ""
    assert "ZZQX" not in st and "ZZQY" not in st
    # Kiian still hears about it once (the first buy alone is too small),
    # then the sealed cooldown holds through the third and fourth buys.
    texts = [body_of(t) for t in tg.texts if "ZZQX" in t]
    assert len(texts) == 1
    assert texts[0].startswith("<b>INSIDER CLUSTER · ZZQX</b>")
    assert private == [("INSIDER_CLUSTER", "LOW")] * 3


def test_a_my_tickers_alert_never_goes_to_the_public_outbox(sec, tg, monkeypatch):
    monkeypatch.setattr(monitor, "MY_TICKERS", monitor.parse_tickers("ZZQX"))
    monkeypatch.setattr(monitor, "_telegram_down", True)
    it = item()
    sec.filing(it, form4_xml(ticker="ZZQX", shares=10000, price=30.0, after=40000))
    monitor.handle_form4(it)
    box = monitor.STATE_DIR / "outbox_monitor.json"
    assert not box.exists() or "ZZQX" not in box.read_text()


def test_a_my_tickers_send_is_not_in_the_logged_count(sec, tg, monkeypatch, capsys):
    monkeypatch.setattr(monitor, "MY_TICKERS", monitor.parse_tickers("ZZQX"))
    it = item()
    sec.filing(it, form4_xml(ticker="ZZQX", shares=10000, price=30.0, after=40000))
    monitor.drain([it], [])
    out = capsys.readouterr().out
    assert len(tg.sent) == 1
    assert [r["priority"] for r in alerts_csv()] == ["LOW"]
    assert "alerts 0" in out and "ZZQX" not in out


def test_a_my_tickers_proposed_sale_leaves_the_same_trace_as_an_unlisted_one(sec, tg, monkeypatch):
    monkeypatch.setattr(monitor, "MY_TICKERS", monitor.parse_tickers("ZZQX"))
    monkeypatch.setattr(monitor, "_telegram_down", True)
    companies(["222222", "ZZQX", "Zzqx Inc"], ["333333", "ZZQY", "Zzqy Inc"])
    for n, cik in ((1, "0000222222"), (2, "0000333333")):
        it = item(form="144", n=n)
        sec.filing(it, form144(150_000_000, cik=cik), form_type="144")
        monitor.handle_form144(it)
    rows = alerts_csv()
    assert [(r["type"], r["priority"]) for r in rows] == [("FORM_144", "LOW")] * 2
    assert not (monitor.STATE_DIR / "outbox_monitor.json").exists()


def test_a_private_message_is_not_printed_when_telegram_is_not_set(sandbox, monkeypatch, capsys):
    monkeypatch.setattr(monitor, "TELEGRAM_TOKEN", "")
    assert monitor.telegram("EARNINGS · ZZQX", outbox=False) is False
    # Nothing at all (review 4): an unlisted name logs no line either.
    assert capsys.readouterr().out == ""


def test_the_monitor_workflow_passes_my_tickers():
    """Review 16 Dec 2026: monitor.yml never passed the secret, so the
    MY_TICKERS part of the names list did nothing."""
    text = (ROOT_DIR / ".github" / "workflows" / "monitor.yml").read_text()
    assert "MY_TICKERS: ${{ secrets.MY_TICKERS }}" in text


def test_seal_pads_so_its_length_says_nothing():
    key = monitor.secret_key("x", frozenset({"ZZQA"}))
    assert len(monitor.seal({"a": []}, key)) == len(monitor.seal({"a": ["ZZQA|2026-12-14"] * 5}, key))
    other = monitor.secret_key("x", frozenset({"ZZQA"}))
    assert other == key
    monkey_token = monitor.TELEGRAM_TOKEN
    try:
        monitor.TELEGRAM_TOKEN = "another-secret"
        assert monitor.secret_key("x", frozenset({"ZZQA"})) != key   # a guessed list is not enough
    finally:
        monitor.TELEGRAM_TOKEN = monkey_token


# ------------------------------------------------ review round 2 (16 Dec 2026)

def test_a_my_tickers_cluster_keeps_no_state_at_all(sec, tg, monkeypatch):
    """Review 2: a sealed cooldown re-sealed every run grew the repo by about
    225 MB a year. The cooldown of a MY_TICKERS cluster is now worked out
    from the LOW rows alerts.csv holds anyway, so nothing private is stored."""
    monkeypatch.setattr(monitor, "MY_TICKERS", monitor.parse_tickers("ZZQX"))
    _cluster(sec, "ZZQX", 0)
    st = monitor.load_json(monitor.CLUSTER_STATE_FILE, {})
    assert st == {}
    assert not hasattr(monitor, "reseal_private")


def test_a_my_tickers_cluster_alerts_again_at_five_insiders(sec, tg, monkeypatch):
    monkeypatch.setattr(monitor, "MY_TICKERS", monitor.parse_tickers("ZZQX"))
    names = ["Alpha Ann", "Beta Bob", "Gamma Gil", "Delta Dan", "Echo Eve", "Fox Fay"]
    for n, who in enumerate(names, 1):
        buy(sec, n, who, 5000, 30, ticker="ZZQX")      # $150K: too small alone
    heads = [body_of(t).split("\n")[0] for t in tg.texts]
    # the cluster at 2 insiders, quiet at 3 and 4, once more at 5, quiet at 6
    assert heads == ["<b>INSIDER CLUSTER · ZZQX</b> · HIGH"] * 2
    assert "5 insiders" in tg.texts[1]
    assert [r["type"] for r in alerts_csv()] == ["INSIDER_CLUSTER"] * 5


def test_a_failing_my_tickers_send_logs_nothing(sec, tg, monkeypatch, capsys):
    from conftest import FakeResponse
    monkeypatch.setattr(monitor, "MY_TICKERS", monitor.parse_tickers("ZZQX"))
    tg.script = [FakeResponse(500)] * 3
    it = item()
    sec.filing(it, form4_xml(ticker="ZZQX", shares=10000, price=30.0, after=40000))
    monitor.handle_form4(it)
    out = capsys.readouterr().out
    assert "telegram attempt" not in out and tg.sent == []


# ------------------------------------------------ review round 3 (16 Dec 2026)

def _row(days_ago, ticker="ZZQX", kind="INSIDER_CLUSTER"):
    when = datetime.now(timezone.utc) - timedelta(days=days_ago)
    monitor.append_csv(monitor.ALERTS_CSV, [when.isoformat(timespec="seconds"), kind, ticker,
                                            "Zzqx Inc", "Someone $100K", 100000, 1, "x", "LOW"])


def test_a_private_cooldown_runs_seven_days_from_the_alert_like_a_public_one(sandbox):
    """Review 3: every cluster buy writes a row, the silenced ones too, so
    'any row in the last 7 days' kept a private cluster quiet for as long
    as buying went on. A public cluster alerts again 7 days after its alert."""
    _row(9)                       # the alert
    _row(4)                       # silenced (inside 7 days of the alert)
    assert monitor.private_cluster_due("ZZQX", 4, "acc-today", "2026-12-15") is True
    _row(2)
    assert monitor.private_cluster_due("ZZQX", 4, "acc-next", "2026-12-15") is False


def test_the_private_milestone_counts_the_same_window_as_the_cluster(sec, tg, monkeypatch):
    """Review 3: the milestone count used a window from today, the cluster
    count one from the trade date, so a late filing could send the
    five-insider alert twice. Same run for a public and a private stock."""
    monkeypatch.setattr(monitor, "MY_TICKERS", monitor.parse_tickers("ZZQX"))
    today = datetime.now(timezone.utc).date()

    def d(k):
        return (today - timedelta(days=k)).isoformat()
    seq = [("Echo e", 5000, d(16)), ("A a", 5000, d(5)), ("B b", 100, d(5)),
           ("C c", 100, d(5)), ("D d", 100, d(5)), ("F f", 100, d(3))]
    for base, t_ in ((0, "ACME"), (100, "ZZQX")):
        for n, (who, sh, date) in enumerate(seq, 1):
            buy(sec, base + n, who, sh, 30, ticker=t_, date=date)
    public = _subtitles(tg, "ACME")
    assert _subtitles(tg, "ZZQX") == public
    assert sum("5 insiders" in s for s in public) == 1


# ------------------------------------------------ review round 4 (16 Dec 2026)

def _subtitles(tg, ticker):
    return [body_of(x).split("\n")[1] for x in tg.texts if f"· {ticker}</b>" in x]


def test_private_milestone_matches_public_when_the_fifth_buyer_was_planned(sec, tg, monkeypatch):
    """Review 4: alert at 2 insiders, quiet at 3 and 4, a 10b5-1 fifth buy
    (no decision, no row), then a sixth buyer. A public cluster alerts
    ("6 insiders", its last alert counted 2); the private one stayed quiet."""
    monkeypatch.setattr(monitor, "MY_TICKERS", monitor.parse_tickers("ZZQX"))
    seq = [("A a", 5000, {}), ("B b", 5000, {}), ("C c", 100, {}), ("D d", 100, {}),
           ("E e", 100, {"planned": True}), ("F f", 100, {})]
    for base, t in ((0, "ACME"), (100, "ZZQX")):
        for n, (who, sh, kw) in enumerate(seq, 1):
            buy(sec, base + n, who, sh, 30, ticker=t, **kw)
    assert _subtitles(tg, "ZZQX") == _subtitles(tg, "ACME")
    assert len(_subtitles(tg, "ACME")) == 2


def test_private_milestone_is_not_sent_twice_when_the_window_slides(sec, tg, monkeypatch):
    """Review 4: alert at 2, milestone at 5; a later trade date then drops
    the oldest buyer out of the window (5 again). Public does not repeat
    the milestone (it recorded 5); the private one did."""
    monkeypatch.setattr(monitor, "MY_TICKERS", monitor.parse_tickers("ZZQX"))
    today = datetime.now(timezone.utc).date()

    def d(k):
        return (today - timedelta(days=k)).isoformat()
    seq = [("A a", 5000, d(16)), ("B b", 10000, d(3)), ("C c", 100, d(3)),
           ("D d", 100, d(3)), ("E e", 100, d(3)), ("F f", 100, d(1))]
    for base, t in ((0, "ACME"), (100, "ZZQX")):
        for n, (who, sh, date) in enumerate(seq, 1):
            buy(sec, base + n, who, sh, 30, ticker=t, date=date)
    assert _subtitles(tg, "ZZQX") == _subtitles(tg, "ACME")


def test_a_failed_private_send_does_not_change_the_next_public_sends_log(sec, tg, monkeypatch, capsys):
    """Review 4: a failed private send set "Telegram is down", so the next
    public alert went straight to the outbox with no attempt lines, unlike
    the same run with an unlisted name."""
    from conftest import FakeResponse

    def run(ticker):
        monkeypatch.setattr(monitor, "_telegram_down", False)
        (monitor.STATE_DIR / "outbox_monitor.json").unlink(missing_ok=True)
        tg.script = [FakeResponse(500)] * 6
        a = item(n=50 if ticker == "ZZQX" else 60)
        sec.filing(a, form4_xml(ticker=ticker, shares=10000, price=30.0, after=40000))
        b = item(n=51 if ticker == "ZZQX" else 61)
        sec.filing(b, form4_xml(ticker="ACME", owner="Pub Lic", shares=10000,
                                price=30.0, after=40000))
        capsys.readouterr()
        monitor.drain([a, b], [])
        return [ln[11:] for ln in capsys.readouterr().out.splitlines()
                if "telegram" in ln or "outbox" in ln]
    monkeypatch.setattr(monitor, "MY_TICKERS", monitor.parse_tickers("ZZQX"))
    assert run("ZZQX") == run("ZZQY")


def test_the_private_cooldown_replays_the_whole_history(sandbox):
    """Review 4: a 56-day window cut a long chain of cluster rows (every 5
    days for 60 days) at the wrong place. Alerts by the whole file: 60, 50,
    40, 30, 20 and 10 days ago, so a new one is due now."""
    for k in range(60, 0, -5):
        _row(k)
    assert monitor.private_cluster_due("ZZQX", 2, "acc-now",
                                       datetime.now(timezone.utc).date().isoformat()) is True
