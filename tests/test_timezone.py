"""Dating records in the workspace's timezone (D27). Fake data only (D3)."""
from __future__ import annotations

from datetime import date, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from tests.fake_report import report_xml
from tests.test_fetch import READY, FakeClock, FakeIbkr, send_ok

from securo_ibkr.flex import local_day, parse_report, time_of_day
from securo_ibkr.mapping import cash_transactions, trade_from_execution
from securo_ibkr.errors import NeedsAuth
from securo_ibkr.plugin import IbkrFlex

SAO_PAULO = ZoneInfo("America/Sao_Paulo")
TOKYO = ZoneInfo("Asia/Tokyo")


@pytest.mark.parametrize(
    ("value", "clock"),
    [
        ("20260812;210000", time(21, 0, 0)),
        ("20260812 21:00:00", time(21, 0, 0)),
        ("2026-08-12T2130", time(21, 30)),
        ("08/12/2026;21:30", time(21, 30)),
        ("20260812", None),
        ("20260812;", None),
        ("20260812;250000", None),
        ("20260812;21h", None),
        ("", None),
        (None, None),
    ],
)
def test_time_of_day(value, clock):
    assert time_of_day(value) == clock


@pytest.mark.parametrize(
    ("value", "zone", "day"),
    [
        ("20260812;210000", SAO_PAULO, date(2026, 8, 12)),  # 22:00 in São Paulo
        ("20260812;210000", TOKYO, date(2026, 8, 13)),  # 10:00 the next morning
        ("20260812;093000", SAO_PAULO, date(2026, 8, 12)),
        # US Eastern keeps daylight saving: 19:30 is 23:30 UTC in August, 00:30 the next day in January.
        ("20260812;193000", ZoneInfo("UTC"), date(2026, 8, 12)),
        ("20260112;193000", ZoneInfo("UTC"), date(2026, 1, 13)),
    ],
)
def test_a_time_of_day_is_read_as_us_eastern_and_dated_in_the_workspace(value, zone, day):
    assert local_day(value, field="f", zone=zone) == day


@pytest.mark.parametrize("value", ["20260812", "20260812;not-a-time"])
def test_without_a_time_of_day_the_day_is_ibkr_s(value):
    assert local_day(value, field="f", zone=TOKYO) == date(2026, 8, 12)


def test_without_a_zone_the_day_is_ibkr_s():
    assert local_day("20260812;210000", field="f", zone=None) == date(2026, 8, 12)


def test_a_bad_date_still_fails():
    with pytest.raises(ValueError, match="not a valid date"):
        local_day("not-a-date;210000", field="Trades / Date/Time", zone=TOKYO)


# An overnight fill: IBKR's trading day is the 13th, but it was made at 21:00 ET on the 12th.
OVERNIGHT = {"conid": "1", "tradeID": "EX-9", "tradeDate": "20260813", "dateTime": "20260812;210000",
             "quantity": "2", "tradePrice": "10", "buySell": "BUY", "currency": "USD"}


@pytest.mark.parametrize(
    ("zone", "day"),
    [(SAO_PAULO, date(2026, 8, 12)), (TOKYO, date(2026, 8, 13)), (None, date(2026, 8, 13))],
)
def test_a_trade_is_dated_by_its_date_time_in_the_workspace(zone, day):
    _, trade = trade_from_execution(OVERNIGHT, zone)
    assert trade.date == day


def test_a_trade_without_date_time_keeps_its_trade_date():
    row = {key: value for key, value in OVERNIGHT.items() if key != "dateTime"}
    _, trade = trade_from_execution(row, SAO_PAULO)
    assert trade.date == date(2026, 8, 13)


def test_cash_activity_is_filtered_by_ibkr_s_day_and_dated_in_the_workspace():
    report = parse_report(report_xml().replace('date="20260810"', 'date="20260810;010000"', 1))
    # 01:00 ET on the 10th is still the 9th in Honolulu, but IBKR's day is the 10th.
    [dividend] = [t for t in cash_transactions(report, "USD", since=date(2026, 8, 10),
                                               zone=ZoneInfo("Pacific/Honolulu"))
                  if t.external_id.endswith("TX-DIV")]
    assert dividend.date == date(2026, 8, 9)


def _sync(timezone_name: str | None, statement_timezone: str | None = None, state: dict | None = None,
          report: str | None = None) -> dict:
    securo = {} if timezone_name is None else {"timezone": timezone_name}
    config = {"query_id": "123"}
    if statement_timezone is not None:
        config["statement_timezone"] = statement_timezone
    context = SimpleNamespace(secrets={"token": "fake-token"}, config=config, securo=securo)
    clock = FakeClock()
    ready = READY if report is None else (200, report.encode())
    plugin = IbkrFlex(http=FakeIbkr(send_ok(), ready), today=lambda: date(2026, 11, 16),
                      fetch_kwargs={"sleep": clock.sleep, "clock": clock})
    return plugin.sync({"state": state or {}}, context)["data"]


def _purchase_dates(data: dict) -> dict[str, str | None]:
    return {h["external_id"]: h.get("purchase_date") for h in data["holdings"]}


def test_sync_dates_in_the_workspace_s_timezone():
    # The position opened at 09:30 ET on 2 January 2025: 04:30 the next day at UTC+14.
    assert _purchase_dates(_sync(None))["U1234567:Core:100001"] == "2025-01-02"
    assert _purchase_dates(_sync("Asia/Tokyo"))["U1234567:Core:100001"] == "2025-01-02"
    assert _purchase_dates(_sync("Pacific/Kiritimati"))["U1234567:Core:100001"] == "2025-01-03"


@pytest.mark.parametrize("timezone_name", ["", "Not/A_Zone", "../etc/passwd"])
def test_a_missing_or_unknown_timezone_keeps_ibkr_s_dates(timezone_name):
    assert _sync(timezone_name) == _sync(None)


def test_a_time_of_day_is_read_in_the_statement_s_zone_when_given():
    # 09:00 in Tokyo is 20:00 the evening before in New York, and 21:00 in São Paulo.
    assert local_day("20260813;090000", field="f", zone=SAO_PAULO, ibkr_zone=TOKYO) == date(2026, 8, 12)
    _, trade = trade_from_execution({**OVERNIGHT, "dateTime": "20260813;090000"}, SAO_PAULO, TOKYO)
    assert trade.date == date(2026, 8, 12)


def test_the_statement_timezone_field_names_the_zone_of_ibkr_s_times():
    # A Japanese account's position opened at 09:30 Tokyo time: still 2 January in Tokyo,
    # but 1 January (19:30) in New York.
    assert _purchase_dates(_sync("Asia/Tokyo", "Asia/Tokyo"))["U1234567:Core:100001"] == "2025-01-02"
    assert _purchase_dates(_sync("America/New_York", "Asia/Tokyo"))["U1234567:Core:100001"] == "2025-01-01"


@pytest.mark.parametrize("value", ["", "  ", "default", "US Eastern", "ET", "America/New_York"])
def test_a_blank_or_us_eastern_statement_timezone_is_the_default(value):
    assert _sync("Pacific/Kiritimati", value) == _sync("Pacific/Kiritimati")


@pytest.mark.parametrize("value", ["Japan Standard", "Not/A_Zone", "../etc/passwd"])
def test_an_unknown_statement_timezone_asks_the_person_to_fix_it(value):
    with pytest.raises(NeedsAuth, match="statement timezone") as exc:
        _sync("Asia/Tokyo", value)
    assert exc.value.code == "statement_timezone_invalid"


def test_a_connection_and_query_from_0_3_keep_syncing():
    # No statement timezone, a Trades section without Date/Time, and a state from 0.3.
    trades = (
        '<Trades><Trade conid="100001" tradeID="EX-1" tradeDate="20261113" quantity="1" '
        'tradePrice="200" buySell="BUY" currency="USD" levelOfDetail="EXECUTION" /></Trades>'
    )
    report = report_xml().replace("</OpenPositions>", "</OpenPositions>" + trades, 1)
    state = {"last_report_end": "2026-11-10", "openings": {}, "closed": {}}
    data = _sync("Asia/Tokyo", state=state, report=report)
    [holding] = [h for h in data["holdings"] if h["external_id"] == "U1234567:Core:100001"]
    assert [(t["external_id"], t["date"]) for t in holding["trades"]] == [("trade:EX-1", "2026-11-13")]


@pytest.mark.parametrize("value", ["20260812,210000", "20260812210000", "202608122100"])
def test_comma_and_no_separator_date_times_are_read(value):
    assert local_day(value, field="f", zone=TOKYO) == date(2026, 8, 13)


def test_an_unreadable_date_time_leaves_the_trade_on_its_trade_date():
    _, trade = trade_from_execution({**OVERNIGHT, "dateTime": "20261345;210000"}, SAO_PAULO)
    assert trade.date == date(2026, 8, 13)


def _trades(data: dict, holding_id: str) -> dict[str, str]:
    [holding] = [h for h in data["holdings"] if h["external_id"] == holding_id]
    return {t["external_id"]: t["date"] for t in holding["trades"]}


def _with_trades(*rows: str) -> str:
    return report_xml().replace("</OpenPositions>", "</OpenPositions><Trades>" + "".join(rows) + "</Trades>", 1)


def test_sync_dates_trades_and_the_opening_buy_in_the_workspace():
    # The first statement starts on 2025-11-16. A sell at 00:30 ET that day is still
    # the 15th in Honolulu, so the opening buy moves to the day before that.
    report = _with_trades(
        '<Trade conid="100001" tradeID="EX-1" tradeDate="20251116" dateTime="20251116;003000" '
        'quantity="-1" tradePrice="200" buySell="SELL" currency="USD" levelOfDetail="EXECUTION" />',
        '<Trade conid="100001" tradeID="EX-2" tradeDate="20251121" dateTime="20251120;210000" '
        'quantity="1" tradePrice="210" buySell="BUY" currency="USD" levelOfDetail="EXECUTION" />',
    )
    honolulu = _trades(_sync("Pacific/Honolulu", report=report), "U1234567:Core:100001")
    assert honolulu == {"opening:U1234567:Core:100001": "2025-11-14",
                        "trade:EX-1": "2025-11-15", "trade:EX-2": "2025-11-20"}
    ibkr = _trades(_sync(None, report=report), "U1234567:Core:100001")
    assert ibkr == {"opening:U1234567:Core:100001": "2025-11-15",
                    "trade:EX-1": "2025-11-16", "trade:EX-2": "2025-11-21"}


def test_sync_dates_cash_activity_and_statement_of_funds_trades_with_a_time():
    report = report_xml().replace('date="20260810"', 'date="20260810;210000"', 1).replace(
        'date="20260812" transactionID="TX-TRADE"',
        'date="20260812;210000" transactionID="TX-TRADE" conid="100001" tradePrice="200" activityCode="BUY"', 1)
    state = {"last_report_end": "2026-08-01", "openings": {}, "closed": {}}
    data = _sync("Asia/Tokyo", state=state, report=report)
    [usd] = [a for a in data["accounts"] if a["currency"] == "USD"]
    assert {t["external_id"]: t["date"] for t in usd["transactions"]}["ibkr:U1234567:USD:TX-DIV"] == "2026-08-11"
    assert _trades(data, "U1234567:Core:100001") == {"trade:TR-1": "2026-08-13"}
