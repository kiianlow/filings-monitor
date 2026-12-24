"""congress.py and trump.py."""

import csv
import json
from datetime import datetime, timedelta, timezone

import pytest

import congress
import monitor
import trump
from conftest import FakeResponse, body_of

UTC = timezone.utc


# =============================================================== congress

WRAPPED = """ID Owner Asset Transaction Type Date Notification Date Amount
SP Berkshire Hathaway Inc. New P 07/28/2026 08/01/2026 $15,001 -
Common Stock (BRK.B) [ST] $50,000
JT NVIDIA Corporation - Common Stock (NVDA) [ST] S (partial) 07/29/2026 08/01/2026 $500,001 - $1,000,000
City of Springfield Revenue Bonds [GS] P 07/30/2026 08/01/2026 $100,001 - $250,000
"""


def test_house_rows_survive_line_wrapping():
    rows = {r["ticker"] or r["asset"]: r for r in congress.extract_house_rows(WRAPPED)}
    assert set(rows) >= {"BRK.B", "NVDA"}
    assert (rows["BRK.B"]["action"], rows["BRK.B"]["low"], rows["BRK.B"]["high"]) == ("BUY", 15001, 50000)
    assert rows["BRK.B"]["trade_date"] == "2026-07-28"
    assert rows["NVDA"]["action"] == "SELL (partial)" and rows["NVDA"]["low"] == 500001
    bond = [r for r in rows.values() if "Springfield" in r["asset"]][0]
    assert bond["ticker"] == "" and bond["low"] == 100001


# Real layout, from a public House PTR (filing 20033725, Jan 2026), trimmed.
# The "D :" lines are the filer's descriptions. The page heading falls in the
# middle of the Tempus trade, exactly as pdfplumber extracts it.
OPTIONS_PTR = """SP Alphabet Inc. - Class A Common P 01/16/2026 01/16/2026 $500,001 -
Stock (GOOGL) [ST] $1,000,000
F S : New
D : Exercised 50 call options purchased 1/14/25 (5,000 shares) at a strike price of $150 with an expiration date of
1/16/26.
SP Alphabet Inc. - Class A Common P 12/30/2025 12/30/2025 $250,001 -
Stock (GOOGL) [OP] $500,000
F S : New
D : Purchased 20 call options with a strike price of $150 and an expiration date of 1/15/27.
SP Apple Inc. - Common Stock (AAPL) P 12/30/2025 12/30/2025 $250,001 -
[OP] $500,000
F S : New
D : Purchased 20 call options with a strike price of $100 and an expiration date of 1/15/27.
SP Tempus AI, Inc. - Class A Common P 01/16/2026 01/16/2026 $50,001 -
ID Owner Asset Transaction Date Notification Amount Cap.
Type Date Gains >
$200?
Stock (TEM) [ST] $100,000
F S : New
SP Walt Disney Company (DIS) [ST] S 12/30/2025 12/30/2025 $1,000,001 -
$5,000,000
F S : New
D : Sold 10,000 shares.
SP GE Aerospace Common Stock (GE) S 06/16/2026 07/17/2026 $1,001 - $15,000
[OP]
F S : New
D : Put Option
"""


def test_option_trades_are_tagged_with_their_side():
    rows = congress.extract_house_rows(OPTIONS_PTR)
    got = {(r["ticker"], r["trade_date"]): (r["asset_type"], r["option_side"]) for r in rows}
    assert got[("GOOGL", "2026-01-16")] == ("ST", "")         # exercise is a stock trade
    assert got[("GOOGL", "2025-12-30")] == ("OP", "calls")
    assert got[("AAPL", "2025-12-30")] == ("OP", "calls")
    assert got[("DIS", "2025-12-30")] == ("ST", "")           # code before the action
    assert got[("GE", "2026-06-16")] == ("OP", "puts")


# Real layout (filing 20033845): the same stock bought twice on one day in
# two accounts. Two trades, and both must survive.
SAME_DAY_PTR = """International Business Machines P 01/08/2026 01/15/2026 $1,001 - $15,000
Corporation Common Stock (IBM)
[ST]
F S: New
S O: Trust > Brokerage #1
International Business Machines P 01/08/2026 01/15/2026 $15,001 -
Corporation Common Stock (IBM) $50,000
[ST]
F S: New
S O: Trust > 401(k)
"""


def test_a_trade_never_takes_the_next_trades_ticker_or_type():
    text = ("SP Walt Disney Company (DIS) [ST] S 12/30/2025 12/30/2025 $1,001 - $15,000\n"
            "F S : New\n"
            "SP Apple Inc. (AAPL) [OP] P 12/30/2025 12/30/2025 $250,001 - $500,000\n"
            "D : Purchased 20 call options.\n")
    rows = {r["action"]: r for r in congress.extract_house_rows(text)}
    dis, aapl = rows["SELL"], rows["BUY"]
    assert (dis["ticker"], dis["asset_type"], dis["option_side"]) == ("DIS", "ST", "")
    assert (aapl["ticker"], aapl["asset_type"], aapl["option_side"]) == ("AAPL", "OP", "calls")


def test_same_stock_same_day_in_two_accounts_is_two_trades():
    rows = congress.extract_house_rows(SAME_DAY_PTR)
    assert sorted((r["ticker"], r["low"], r["high"]) for r in rows) == [
        ("IBM", 1001, 15000), ("IBM", 15001, 50000)]


def test_a_page_break_inside_a_trade_no_longer_breaks_its_amount():
    tem = [r for r in congress.extract_house_rows(OPTIONS_PTR) if r["ticker"] == "TEM"][0]
    assert (tem["low"], tem["high"]) == (50001, 100000)       # was 50001 - 200


def test_government_and_corporate_debt_codes_are_not_equity():
    assert not congress.is_equity({"ticker": "XYZ", "asset": "Something", "asset_type": "GS"})
    assert not congress.is_equity({"ticker": "XYZ", "asset": "Something", "asset_type": "CS"})
    assert congress.is_equity({"ticker": "XYZ", "asset": "Something", "asset_type": "ST"})
    assert congress.is_equity({"ticker": "XYZ", "asset": "Something"})       # no code


def test_options_are_named_in_the_filing_alert(house, tg):
    house["index"] = [filing("20009")]
    house["pdf"]["20009"] = congress.extract_house_rows(OPTIONS_PTR)
    run_house()
    msg = body_of(tg.texts[0])
    assert "BUY GOOGL" in msg and "calls" in msg and "puts" in msg
    lines = [ln for ln in msg.split("\n") if ln.startswith("SELL DIS")]
    assert lines and "calls" not in lines[0] and "puts" not in lines[0]
    rows = list(csv.DictReader(congress.TRADES_CSV.open()))
    assert {r["ticker"]: r["asset_type"] for r in rows}["AAPL"] == "OP"


def test_old_trade_log_gets_the_new_column_without_touching_its_rows():
    old_header = congress.TRADES_HEADER[:-1]
    body = ('2026-08-27T08:19:04+00:00,House,Jane Doe,PINS,"Pinterest, Inc.",SELL,'
            '15001,50000,2026-08-07,2026-08-07,0,LOW,https://example/1.pdf\r\n')
    with congress.TRADES_CSV.open("w", newline="", encoding="utf-8") as f:
        csv.writer(f).writerow(old_header)
        f.write(body)
    congress.ensure_trades_csv()
    text = congress.TRADES_CSV.read_bytes().decode("utf-8")
    assert text.split("\r\n")[0] == ",".join(congress.TRADES_HEADER)
    assert text.endswith(body)
    once = congress.TRADES_CSV.read_bytes()
    congress.ensure_trades_csv()                                   # already current
    assert congress.TRADES_CSV.read_bytes() == once
    row = list(csv.DictReader(congress.TRADES_CSV.open()))[0]
    assert row["ticker"] == "PINS" and row["asset_type"] is None


def test_unknown_trade_log_layout_is_left_alone():
    with congress.TRADES_CSV.open("w", newline="", encoding="utf-8") as f:
        f.write("something,else\r\n1,2\r\n")
    congress.ensure_trades_csv()
    assert congress.TRADES_CSV.read_bytes() == b"something,else\r\n1,2\r\n"


def test_amounts_and_bands():
    assert congress.parse_amount("$1,001 - $15,000") == (1001, 15000)
    assert congress.parse_amount("Over $50,000,000") == (50000000, 50000000)
    assert congress.parse_amount("none") == (0, 0)
    # 16 Dec 2026 (Kiian): an ordinary member's trade must start at $250,001.
    assert [congress.classify(x) for x in (15001, 50001, 100001, 250001, 500001)] == [
        "LOW", "LOW", "LOW", "MEDIUM", "HIGH"]
    assert congress.PUSH_MIN_AMOUNT == 250_001
    assert congress.amount_label(0, 0) == "not disclosed"


@pytest.mark.parametrize("asset,ticker,equity", [
    ("NVIDIA Corporation - Common Stock", "NVDA", True),
    ("Brookfield Renewable Partners L.P", "BEP", True),          # was wrongly blocked
    ("Energy Transfer LP Common Units", "ET", True),             # was wrongly blocked
    ("Perella Weinberg Partners - Class A", "PWP", True),        # was wrongly blocked
    ("Dorchester Minerals, L.P. - Common", "DMLP", True),        # was wrongly blocked
    ("Springfield Family Holdings LLC", "", False),              # private: no ticker
    ("U.S. Treasury Bill", "", False),
    ("Acme Corp 5.25% Senior Notes", "ACME", False),             # debt, even with a ticker
    ("Big City Municipal Bond Fund", "BCM", False),
])
def test_is_equity(asset, ticker, equity):
    assert congress.is_equity({"asset": asset, "ticker": ticker}) is equity


@pytest.mark.parametrize("name,hit", [
    ("Nancy Pelosi", True), ("Daniel Crenshaw", True), ("Michael Patrick Guest", True),
    ("Terri A. Sewell", True), ("Debbie Wasserman Schultz", True), ("Mike Johnson", True),
    ("Julie Johnson", False), ("Scott Peters", False), ("Scott Scott Franklin", False),
    ("Rick Scott", True), ("Pelosi", False), ("", False), ("Roger Williams Jr.", True),
])
def test_notable_member_matching(name, hit):
    assert congress.is_notable_member(name) is hit


def test_january_reads_last_years_index_too():
    assert congress.index_years(datetime(2027, 1, 5, tzinfo=UTC)) == [2027, 2026]
    assert congress.index_years(datetime(2027, 2, 1, tzinfo=UTC)) == [2027]
    assert congress.index_years(datetime(2026, 12, 31, tzinfo=UTC)) == [2026]


def filing(doc_id, days_ago=1, member="Nancy Pelosi", year=None):
    d = datetime.now(UTC) - timedelta(days=days_ago)
    return {"doc_id": doc_id, "member": member, "state": "CA11",
            "filed": d.strftime("%m/%d/%Y"), "year": str(year or d.year)}


BIG_TRADE = [{"asset": "NVIDIA Corporation", "ticker": "NVDA", "action": "BUY",
              "low": 1000001, "high": 5000000, "trade_date": "2026-10-20"}]


@pytest.fixture
def house(tg, monkeypatch):
    monkeypatch.setattr(monitor, "OUTBOX_NAME", "congress")
    world = {"index": [], "pdf": {}}
    monkeypatch.setattr(congress, "fetch_house_index", lambda year: world["index"])
    monkeypatch.setattr(congress, "parse_house_pdf",
                        lambda doc, year: world["pdf"].get(doc, [dict(t) for t in BIG_TRADE]))
    with congress.TRADES_CSV.open("w", newline="") as f:
        csv.writer(f).writerow(congress.TRADES_HEADER)
    return world


def run_house():
    seen = monitor.Ledger(congress.SEEN_FILE, congress.SEEN_MAX)
    health = {}
    congress.run_house(seen, health)
    seen.save()
    return seen, health


def test_one_message_per_filing_and_every_trade_logged(house, tg):
    house["index"] = [filing("20001")]
    house["pdf"]["20001"] = [dict(BIG_TRADE[0]),
                             {"asset": "Small Co", "ticker": "SML", "action": "SELL",
                              "low": 1001, "high": 15000, "trade_date": "2026-10-21"},
                             {"asset": "U.S. Treasury Bill", "ticker": "", "action": "BUY",
                              "low": 250001, "high": 500000, "trade_date": "2026-10-22"}]
    seen, health = run_house()
    assert len(tg.sent) == 1 and "house" in health and "H|20001" in seen
    msg = body_of(tg.texts[0])
    head, sub = msg.split("\n")[:2]
    assert head.startswith("<b>CONGRESS FILING</b>")
    assert head.endswith("</b> · HIGH · ★ WATCHLIST") and sub.startswith("Nancy Pelosi · ")
    assert "BUY NVDA" in msg and "SELL SML" in msg            # watchlist: small trades too
    assert "Treasury" not in msg and "Left out   1 not a stock" in msg
    assert "ptr-pdfs" in msg and "/20001.pdf" in msg
    rows = list(csv.DictReader(congress.TRADES_CSV.open()))
    assert len(rows) == 3


def test_ordinary_member_only_pushes_trades_over_the_floor(house, tg):
    house["index"] = [filing("20002", member="Jane Ordinary")]
    house["pdf"]["20002"] = [{"asset": "Small Co", "ticker": "SML", "action": "BUY",
                              "low": 15001, "high": 50000, "trade_date": "2026-10-21"}]
    run_house()
    assert tg.sent == []
    assert len(list(csv.DictReader(congress.TRADES_CSV.open()))) == 1


def trade(ticker, low, high, asset_type="ST", asset=None, action="BUY", day="2026-11-20"):
    return {"asset": asset or f"{ticker} Inc - Common Stock", "ticker": ticker,
            "action": action, "low": low, "high": high, "trade_date": day,
            "asset_type": asset_type, "option_side": ""}


def test_ordinary_member_needs_a_single_trade_of_250k(house, tg):
    """Kiian, 16 Dec 2026: every member who is not famous only for one
    trade whose band starts at $250,001. Smaller ones are logged only."""
    house["index"] = [filing("20031", member="Jane Ordinary"),
                      filing("20032", member="John Ordinary")]
    house["pdf"]["20031"] = [trade("ZZQA", 100001, 250000), trade("ZZQB", 50001, 100000)]
    house["pdf"]["20032"] = [trade("ZZQC", 250001, 500000), trade("ZZQD", 1001, 15000),
                             trade("ZZQE", 15001, 50000)]
    run_house()
    assert len(tg.sent) == 1                                  # 20031 had none: not sent
    msg = body_of(tg.texts[0])
    assert "John Ordinary" in msg and "BUY ZZQC" in msg
    assert "ZZQD" not in msg and "ZZQE" not in msg            # only qualifying lines
    assert "Left out   2 smaller" in msg
    assert len(list(csv.DictReader(congress.TRADES_CSV.open()))) == 5   # all logged
    seen = json.loads(congress.SEEN_FILE.read_text())
    assert "H|20031" in seen and "H|20032" in seen            # handled, not retried


def test_famous_member_alerts_at_any_size(house, tg):
    house["index"] = [filing("20033", member="Nancy Pelosi")]
    house["pdf"]["20033"] = [trade("ZZQA", 1001, 15000)]
    run_house()
    assert len(tg.sent) == 1 and "BUY ZZQA" in body_of(tg.texts[0])


def test_only_stocks_and_stock_options_reach_the_phone(house, tg):
    house["index"] = [filing("20034", member="Nancy Pelosi")]
    house["pdf"]["20034"] = [
        trade("ZZQA", 1000001, 5000000),                                  # stock
        trade("ZZQB", 250001, 500000, asset_type="OP"),                   # options
        trade("ZZQFX", 1000001, 5000000, asset_type="MF", asset="Zzq Growth Fund"),
        trade("ZZQE", 1000001, 5000000, asset_type="EF", asset="Zzq Sector ETF"),
        trade("", 1000001, 5000000, asset_type="GS", asset="U.S. Treasury Note"),
        trade("", 250001, 500000, asset_type="CS", asset="Zzq Inc Note 5% MAT 2030"),
        trade("ZZQO", 250001, 500000, asset_type="OT", asset="Zzq Credit Fund"),
        trade("", 1000001, 5000000, asset_type="PS", asset="Private Zzq Holdings"),
    ]
    run_house()
    msg = body_of(tg.texts[0])
    assert "BUY ZZQA" in msg and "BUY ZZQB" in msg
    for gone in ("ZZQFX", "ZZQE", "Treasury", "ZZQO", "Private"):
        assert gone not in msg, gone
    assert "Left out   6 not stocks" in msg


def test_funds_and_bonds_alone_are_not_sent_even_for_a_famous_member(house, tg):
    house["index"] = [filing("20035", member="Nancy Pelosi")]
    house["pdf"]["20035"] = [trade("", 5000001, 25000000, asset_type="GS",
                                   asset="U.S. Treasury Bill")]
    run_house()
    assert tg.sent == []
    assert len(list(csv.DictReader(congress.TRADES_CSV.open()))) == 1


@pytest.mark.parametrize("row,stock", [
    (trade("ZZQN", 1, 2, asset_type="ST"), True),
    (trade("ZZQN", 1, 2, asset_type="OP"), True),
    (trade("ZZQN", 1, 2, asset_type="EF"), False),
    (trade("APHKX", 1, 2, asset_type="MF"), False),
    (trade("", 1, 2, asset_type="ST"), False),                # no ticker, nothing to show
    # Older PDFs print no type code: judged by name and ticker shape.
    (trade("ZZQN", 1, 2, asset_type="", asset="Zzqn Corporation - Common Stock"), True),
    (trade("KRSOX", 1, 2, asset_type="", asset="KKR Real Estate Select Trust Class U"), False),
    (trade("SPY", 1, 2, asset_type="", asset="SPDR S&P 500 ETF Trust"), False),
    (trade("ZZQF", 1, 2, asset_type="", asset="Zzq Income Fund Class I"), False),
    (trade("ET", 1, 2, asset_type="", asset="Energy Transfer LP Common Units"), True),
])
def test_is_stock(row, stock):
    assert congress.is_stock(row) is stock


def test_house_stops_when_out_of_time_and_leaves_the_rest_unseen(house, tg, monkeypatch):
    house["index"] = [filing("30001"), filing("30002")]
    monkeypatch.setattr(congress, "RUN_STARTED", congress.time.monotonic() - 10_000)
    seen, _ = run_house()
    assert tg.sent == [] and "H|30001" not in seen and "H|30002" not in seen


def test_old_backlog_is_absorbed_silently(house, tg):
    house["index"] = [filing("20003", days_ago=40)]
    seen, _ = run_house()
    assert tg.sent == [] and "H|20003" in seen


def test_scanned_filing_gets_the_open_manually_message(house, tg):
    house["index"] = [filing("20004")]
    house["pdf"]["20004"] = []
    run_house()
    assert body_of(tg.texts[0]).startswith("<b>CONGRESS FILING · OPEN MANUALLY</b>")


def test_pdf_that_fails_to_download_is_retried_not_reported_as_unreadable(house, tg):
    house["index"] = [filing("20005")]
    house["pdf"]["20005"] = None                              # download failed
    seen, _ = run_house()
    assert tg.sent == [] and "H|20005" not in seen
    assert json.loads(congress.RETRY_FILE.read_text()) == {"20005": 1}
    house["pdf"]["20005"] = [dict(BIG_TRADE[0])]              # the Clerk recovers
    seen, _ = run_house()
    assert len(tg.sent) == 1 and "H|20005" in seen
    assert not congress.RETRY_FILE.exists()


def test_pdf_that_never_downloads_is_reported_after_six_tries(house, tg):
    house["index"] = [filing("20006")]
    house["pdf"]["20006"] = None
    for _ in range(congress.MAX_PDF_TRIES - 1):
        seen, _ = run_house()
        assert tg.sent == [] and "H|20006" not in seen
    seen, _ = run_house()
    assert "H|20006" in seen
    assert body_of(tg.texts[0]).startswith("<b>CONGRESS FILING · OPEN MANUALLY</b>")


def test_alert_cap_leaves_the_remaining_filings_for_the_next_run(house, tg, monkeypatch):
    monkeypatch.setattr(congress, "MAX_ALERTS_PER_RUN", 2)
    house["index"] = [filing(str(30000 + i)) for i in range(5)]
    seen, _ = run_house()
    assert len(tg.sent) == 2 and len(seen) == 2
    monkeypatch.setattr(congress, "alerts_sent", 0)           # a new run
    seen, _ = run_house()
    assert len(tg.sent) == 4 and len(seen) == 4


def test_newest_filing_first_across_a_year_boundary(house, tg, monkeypatch):
    monkeypatch.setattr(congress, "MAX_FILINGS_PER_RUN", 1)
    now = datetime.now(UTC)
    older = {"doc_id": "111", "member": "Nancy Pelosi", "state": "CA",
             "filed": (now - timedelta(days=5)).strftime("%m/%d/%Y"), "year": "2026"}
    newer = {"doc_id": "222", "member": "Nancy Pelosi", "state": "CA",
             "filed": (now - timedelta(days=1)).strftime("%m/%d/%Y"), "year": "2026"}
    house["index"] = [older, newer]
    seen, _ = run_house()
    assert "H|222" in seen and "H|111" not in seen


def test_house_index_failure_leaves_health_unstamped(house, tg, monkeypatch):
    monkeypatch.setattr(congress, "fetch_house_index", lambda year: None)
    _, health = run_house()
    assert health == {}


def test_missing_new_year_index_is_not_a_failure_in_january(house, tg, monkeypatch):
    monkeypatch.setattr(congress, "index_years", lambda now: [2027, 2026])
    monkeypatch.setattr(congress, "fetch_house_index",
                        lambda year: None if year == 2027 else [filing("20007")])
    seen, health = run_house()
    assert "house" in health and "H|20007" in seen


# ================================================================== trump

@pytest.fixture
def sec_names(sandbox):
    monitor.save_json(monitor.SEC_COMPANIES_FILE, [
        ["1", "SNAP", "Snap Inc"], ["2", "SNA", "Snap-on Inc"],
        ["3", "GSBD", "Goldman Sachs BDC, Inc."], ["4", "ZS", "Zscaler, Inc."],
        ["5", "TH", "Target Hospitality Corp."]])
    return sandbox


@pytest.mark.parametrize("name,want", [
    ("Apple Inc", "AAPL"),                       # exact
    ("SNAP INC CLASS A", "SNAP"),                # was SNA (Snap-on)
    ("IDEXX LABS INC", "IDXX"),                  # was IEX (IDEX Corp)
    ("IDEXCORP I", "IEX"),                       # run-together suffix plus OCR noise
    ("NETFLIXINC", "NFLX"), ("LINDEPLCF", "LIN"),
    ("PFIZER INC I", "PFE"), ("CHUBB LTD F", "CB"), ("BOEING PANY", "BA"),
    ("AMAZON.COM INC", "AMZN"), ("MERCK & CO INC", "MRK"),
    ("OLD DOMINION FREIGHT LINES INC", "ODFL"), ("CONSTELLATION ENERGY COR", "CEG"),
    ("ADVANCED MICRO DEVIC", "AMD"), ("INTERCONTINENTAL EXCHANG", "ICE"),
    ("FOX CORP CLA", "FOXA"), ("FOX CORP CLB", "FOX"),
    ("Zscaler Inc", "ZS"),                       # SEC list
    ("Goldman Sachs BDC Inc", "GSBD"),           # SEC list beats the "goldman sachs" prefix
    ("Target Hospitality Corp", "TH"),           # SEC list, not TGT
    ("Target Hospitality Partners", ""),         # unknown: never guessed as TGT
    ("Dow Jones Industrial Index", ""),          # not DOW
    ("Newsmax Inc", ""),                         # not NWSA
    ("Klarna Group", ""),                        # not KLAC
    ("Applied", ""),                             # too short to trust as a truncation
    ("= INC", ""), ("", ""),
])
def test_resolve_ticker_never_guesses(sec_names, name, want):
    assert trump.resolve_ticker(name) == want


OCR = """1 | Apple Inc Purchase 09/02/2026 $1,000,001 - $5,000,000
2 NVIDIA CORP wurchase 09/03/2026 $500,001 - $1,000,000
s Howmet Aerospace Inc Sale 09/04/2026 $15,002 - $50,000
4 City of Austin Texas Revenue Bonds due 2031 Purchase 09/05/2026 $250,001 - $500,000
5 NVIDIA CORP Purchase 09/08/2026 $500,001 - $1,000,000
garbage line with no trade in it
"""


def test_278t_rows_tolerate_ocr_damage(sec_names):
    rows = trump.extract_rows(OCR)
    assert [(r["ticker"], r["action"], r["low"], r["high"]) for r in rows[:3]] == [
        ("AAPL", "BUY", 1000001, 5000000), ("NVDA", "BUY", 500001, 1000000),
        ("HWM", "SELL", 15001, 50000)]                            # $15,002 snapped to the band
    assert rows[0]["trade_date"] == "2026-09-02"
    equities = [r for r in rows if trump.is_equity(r)]
    assert len(rows) == 5 and len(equities) == 4                  # the bond is dropped
    agg = {(a["ticker"], a["action"]): a for a in trump.aggregate(equities)}
    nv = agg[("NVDA", "BUY")]
    assert (nv["count"], nv["low"], nv["high"]) == (2, 1000002, 2000000)


def test_trump_filing_message_and_csv(sec_names, tg):
    with trump.TRADES_CSV.open("w", newline="") as f:
        csv.writer(f).writerow(trump.TRADES_HEADER)
    rows = trump.extract_rows(OCR)
    assert trump.send_filing("Donald-J-Trump-10.01.2026-278T.pdf", "https://x/y.pdf",
                             "2026-10-01", rows) is True
    msg = body_of(tg.texts[0])
    head, sub = msg.split("\n")[:2]
    assert head.startswith("<b>TRUMP 278-T</b>") and sub.startswith("Equity trades")
    assert "BUY AAPL   $1M-$5M · 1x" in msg
    assert "BUY NVDA   $1M-$2M · 2x" in msg
    assert "HWM" not in msg                                       # under the $1M floor
    logged = list(csv.DictReader(trump.TRADES_CSV.open()))
    assert len(logged) == 4 and logged[0]["ticker"] == "AAPL"     # every equity row


def test_discovery_falling_back_to_seeds_is_stamped_as_a_failure(sec_names, tg, monkeypatch):
    monkeypatch.setattr(monitor, "OUTBOX_NAME", "trump")
    monkeypatch.setattr(trump.sys, "argv", ["trump.py"])
    monkeypatch.setattr(trump.session, "get", lambda url, timeout=None: FakeResponse(503))
    trump.main()
    st = json.loads((monitor.STATE_DIR / "trump_state.json").read_text())
    assert st["last_error"] == "discovery failed, only the seed list"
    assert st["fail_count"] == 1 and "last_ok" not in st and st["documents"] == 5
    assert tg.sent == []                                          # old seeds absorbed silently


def test_live_index_is_stamped_healthy(sec_names, tg, monkeypatch):
    monkeypatch.setattr(trump.sys, "argv", ["trump.py"])
    page = ('<a href="/201/Presiden.nsf/PAS+Index/ABCDEF0123456789ABCDEF0123456789/'
            '$FILE/Donald-J-Trump-01.02.2020-278T.pdf">x</a>')
    monkeypatch.setattr(trump.session, "get", lambda url, timeout=None: FakeResponse(200, page))
    trump.main()
    st = json.loads((monitor.STATE_DIR / "trump_state.json").read_text())
    assert "last_ok" in st and st["fail_count"] == 0 and st["documents"] == 1
    assert json.loads(trump.SEEN_FILE.read_text())[0].endswith("278T.pdf")


def test_only_documents_on_oge_gov_are_ever_downloaded():
    assert trump.is_official("https://extapps2.oge.gov/201/Presiden.nsf/x/$FILE/a.pdf")
    assert trump.is_official("https://www.oge.gov/web/a.pdf")
    for bad in ("https://evil.example/Donald-J-Trump-01.02.2026-278T.pdf",
                "http://extapps2.oge.gov/a.pdf",                   # not https
                "https://oge.gov.evil.example/a.pdf", "https://notoge.gov/a.pdf", ""):
        assert not trump.is_official(bad), bad
    page = ('<a href="https://evil.example/Donald-J-Trump-01.02.2026-278T.pdf">x</a>'
            '<a href="/201/Presiden.nsf/PAS+Index/ABCDEF0123456789ABCDEF0123456789/'
            '$FILE/Donald-J-Trump-03.04.2026-278T.pdf">y</a>')
    found = trump.harvest(page)
    assert len(found) == 1 and found[0]["url"].startswith("https://extapps2.oge.gov/")


def test_snap_and_label_date():
    assert trump.snap(15002, trump.BANDS) == 15001
    assert trump.snap(77777, trump.BANDS) == 77777
    assert trump.label_date("Donald-J-Trump-08.12.2026-278T.pdf") == "2026-08-12"
    assert trump.label_date("nothing here") == ""
    assert trump.is_trump_278t("Trump, Donald J.-05.08.2026-278T(2).pdf")
    assert not trump.is_trump_278t("Vance-JD-278T.pdf")
