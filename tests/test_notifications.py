"""What a sync tells the person through Securo's notifications (D28). Everything here is made up (D3)."""
from __future__ import annotations

import ast
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from securo_ibkr import flex, i18n, notices
from securo_ibkr.errors import NeedsAuth
from securo_ibkr.i18n import LOCALES, texts
from securo_ibkr.plugin import IbkrFlex
from tests.test_fetch import FakeClock, FakeIbkr, flex_error, send_ok

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = json.loads((ROOT / "securo-plugin.json").read_text(encoding="utf-8"))
CONTEXT = SimpleNamespace(secrets={"token": "fake-token-123456"}, config={"query_id": "123"}, securo={})
MONDAY = datetime(2026, 11, 16, 12, tzinfo=timezone.utc)


def position(conid: str = "1", units: str = "10", name: str = "EXAMPLE CORP", **fields: str) -> str:
    row = {"conid": conid, "currency": "USD", "assetCategory": "STK", "symbol": f"SYM{conid}", "description": name,
           "position": units, "multiplier": "1", "markPrice": "5", "positionValue": "50", "costBasisMoney": "40",
           "isin": "", "side": "Long", "openDateTime": "", **fields}
    return element("OpenPosition", row)


def trade(units: str, conid: str = "1", id: str = "T1", without: tuple[str, ...] = (), **fields: str) -> str:
    row = {"conid": conid, "currency": "USD", "assetCategory": "STK", "symbol": f"SYM{conid}",
           "description": "EXAMPLE CORP", "tradeID": id, "tradeDate": "20261112", "quantity": units,
           "tradePrice": "5", "multiplier": "1", "buySell": "SELL" if units.startswith("-") else "BUY", **fields}
    return element("Trade", {k: v for k, v in row.items() if k not in without})


def fund(trade_id: str = "T1", **fields: str) -> str:
    row = {"currency": "USD", "date": "20261112", "transactionID": "X1", "tradeID": trade_id, "symbol": "SYM1",
           "activityCode": "BUY", "activityDescription": "Buy", "amount": "-10", "balance": "0", **fields}
    return element("StatementOfFundsLine", row)


def element(tag: str, attributes: dict[str, str]) -> str:
    return f"<{tag} " + " ".join(f'{k}="{v}"' for k, v in attributes.items()) + "/>"


def statement(*positions: str, trades: str | None = "", funds: str = "") -> tuple[int, bytes]:
    """A statement with these positions. `trades=None` is a query without the Trades section."""
    section = "" if trades is None else f"<Trades>{trades}</Trades>"
    return 200, (
        '<FlexQueryResponse><FlexStatements count="1"><FlexStatement accountId="U1234567">'
        '<AccountInformation accountId="U1234567" name="Example" currency="USD"/>'
        '<CashReport><CashReportCurrency currency="USD" endingCash="1"/></CashReport>'
        f"<StmtFunds>{funds}</StmtFunds><OpenPositions>{''.join(positions)}</OpenPositions>{section}"
        "</FlexStatement></FlexStatements></FlexQueryResponse>"
    ).encode()


class Connection:
    """One connection synced day after day, its state going through JSON as in Securo."""

    def __init__(self, first: tuple[int, bytes]) -> None:
        self.now, self.state, self.query_id = MONDAY, {}, "123"
        self.told = self.sync(first)

    def sync(self, *report: tuple[int, bytes]) -> list[dict]:
        clock = FakeClock()
        http = FakeIbkr(*([send_ok(), *report] if report else []))
        plugin = IbkrFlex(http=http, now=lambda: self.now,
                          fetch_kwargs={"sleep": clock.sleep, "clock": clock, "now": lambda: self.now})
        result = json.loads(json.dumps(plugin.sync({"state": self.state}, SimpleNamespace(
            secrets=CONTEXT.secrets, config={"query_id": self.query_id}, securo={}))))
        self.state = result["state"]
        return result["notifications"]

    def next_day(self, report: tuple[int, bytes]) -> list[dict]:
        self.now += timedelta(days=1)
        return self.sync(report)


def english(told: list[dict]) -> str:
    (only,) = told
    return only["text"]["en"]


# --- a position that changed without a trade ------------------------------------------


@pytest.mark.parametrize("units, trades", [
    ("10", ""),
    ("15", trade("5")),
    ("4", trade("-6")),
    ("10", trade("5", id="T1") + trade("-5", id="T2")),
    ("10.00005", ""),  # the rounding Securo allows too
])
def test_a_position_its_trades_explain_tells_nothing(units, trades):
    account = Connection(statement(position()))
    assert account.told == []
    assert account.next_day(statement(position(units=units), trades=trades)) == []


def test_a_position_sold_out_by_its_trades_tells_nothing():
    account = Connection(statement(position()))
    assert account.next_day(statement(trades=trade("-10"))) == []
    assert account.next_day(statement()) == []  # still listed as sold, no longer held


def test_a_split_is_told_once_under_one_key_and_then_forgotten():
    account = Connection(statement(position()))
    told = account.next_day(statement(position(units="40")))
    assert [(n["kind"], n["key"], n["link"]) for n in told] == [
        ("position-changed", "2026-11-16", {"connection": True})]
    assert english(told).startswith("Your EXAMPLE CORP position changed at IBKR without a trade")
    assert "EXAMPLE CORP" in told[0]["text"]["pt-BR"]

    # Syncs that read no statement return it again, in case Securo couldn't store it.
    assert account.sync() == told
    assert account.next_day(statement(position(units="40"))) == told
    assert account.next_day(statement(position(units="40"))) == told
    assert account.next_day(statement(position(units="40"))) == []
    assert "changed" not in account.state


def test_a_position_that_is_gone_without_a_sale_is_told_by_the_name_it_had():
    # An option that expired: IBKR closes it at a price of 0, which is no trade to sync.
    option = {"multiplier": "100", "assetCategory": "OPT"}
    account = Connection(statement(position(units="1", name="EXMP JAN 2026 200 Put", **option)))
    expired = trade("-1", tradePrice="0", **option)
    assert "EXMP JAN 2026 200 Put" in english(account.next_day(statement(trades=expired)))


def test_a_position_that_arrives_without_a_buy_is_told():
    account = Connection(statement())
    assert "EXAMPLE CORP" in english(account.next_day(statement(position())))


def test_many_changes_in_a_statement_are_one_notification():
    account = Connection(statement(*(position(str(n), name=f"CORP {n}") for n in range(30))))
    text = english(account.next_day(statement()))
    assert text.startswith("Some positions changed") and text.endswith("show: CORP 0, CORP 1, CORP 2 (+27).")


def test_short_positions_are_not_told():
    # Securo keeps no trades for them (D17).
    account = Connection(statement(position(units="-1")))
    assert account.next_day(statement(position(units="-3"))) == []
    assert account.next_day(statement()) == []


def test_a_position_that_goes_from_long_to_short_is_not_told():
    account = Connection(statement(position()))
    # Without its trades: with them there would be nothing to tell either way.
    assert account.next_day(statement(position(units="-3"))) == []


def test_a_short_that_opened_and_expired_between_statements_is_not_told():
    account = Connection(statement(position()))
    sold = {"conid": "7", "id": "S", "assetCategory": "OPT", "multiplier": "100"}
    assert account.next_day(statement(position(), trades=trade("-1", **sold))) == []
    assert account.next_day(statement(position(), trades=trade("-1", openCloseIndicator="O", **sold))) == []
    # A sale said to close what was never held is a change: it arrived without a buy.
    told = account.next_day(statement(position(), trades=trade("-1", openCloseIndicator="C", **sold)))
    assert [n["kind"] for n in told] == ["position-changed"]


@pytest.mark.parametrize("units, told", [("1000000.5", False), ("1000002", True)])
def test_the_rounding_allowed_grows_with_the_position_as_in_securo(units, told):
    account = Connection(statement(position(units="1000000")))
    assert bool(account.next_day(statement(position(units=units)))) is told


def test_one_position_under_a_new_conid_is_named_once():
    account = Connection(statement(position("1")))
    assert english(account.next_day(statement(position("2")))).startswith("Your EXAMPLE CORP position")


def test_a_change_in_a_statement_of_several_days_is_kept_under_its_last_day():
    account = Connection(statement(position()))
    account.now += timedelta(days=4)
    (told,) = account.sync(statement(position(units="40")))
    assert told["key"] == "2026-11-19"


@pytest.mark.parametrize("positions, trades", [
    ("", trade("1", id="A", **{"multiplier": "100", "assetCategory": "OPT"})),  # bought, then expired
    (position(units="10"), trade("100")),  # bought, then a reverse split
])
def test_the_first_statement_tells_of_trades_that_do_not_add_up(positions, trades):
    told = Connection(statement(positions, trades=trades)).told
    assert [n["kind"] for n in told] == ["position-changed"]


@pytest.mark.parametrize("units, trades", [
    ("10", trade("4")), ("10", trade("-4")), ("10", trade("-20", id="A") + trade("5", id="B")),
])
def test_the_first_statement_does_not_tell_what_its_opening_buy_explains(units, trades):
    assert Connection(statement(position(units=units), trades=trades)).told == []


def test_a_query_that_is_now_for_another_account_is_not_a_change():
    account = Connection(statement(position()))
    other = statement(position("5", name="OTHER"))
    assert account.next_day((other[0], other[1].replace(b"U1234567", b"U7654321"))) == []


def test_a_state_from_0_4_starts_comparing_at_the_next_statement():
    account = Connection(statement(position()))
    del account.state["held"]
    assert account.next_day(statement(position(units="40"))) == []
    assert account.next_day(statement(position(units="80"))) != []


def test_days_no_statement_covered_are_not_taken_for_a_change():
    account = Connection(statement(position()))
    account.now += timedelta(days=500)  # a statement goes back a year at most
    assert account.sync(statement(position(units="40"))) == []


# --- a query that leaves out what trades need -----------------------------------------


def test_a_trade_that_needs_the_trades_section_is_told_until_the_query_has_it():
    account = Connection(statement(position(), trades=None, funds=fund()))
    assert [(n["kind"], n["key"]) for n in account.told] == [("query-to-fix", "trades")]
    assert "no Trades section" in english(account.told)

    assert account.sync() == account.told  # read nothing: it still holds
    # A statement without trades doesn't show a fix, nor whether the bigger position came from one it can't list.
    assert account.next_day(statement(position(units="20"), trades=None)) == account.told
    assert account.next_day(statement(position(units="20"))) == []


@pytest.mark.parametrize("funds", [
    "",
    fund(tradeQuantity="2", tradePrice="5"),  # enough to sync it from there
    fund(symbol="EUR.USD"),
    fund(activityCode="FOREX"),
    fund(assetCategory="CASH"),
])
def test_a_query_without_trades_that_misses_nothing_is_not_told(funds):
    assert Connection(statement(position(), trades=None, funds=funds)).told == []


def test_missing_trade_fields_are_named_until_a_trade_has_them():
    account = Connection(statement(position(), trades=trade("5", without=("conid", "tradePrice"))))
    assert english(account.told).endswith("save it: Conid, TradePrice. This goes away with your next trade.")
    assert account.next_day(statement(position())) == account.told  # no trade to tell by
    fx = trade("100", conid="9", id="FX", symbol="EUR.USD", assetCategory="CASH")
    assert account.next_day(statement(position(), trades=fx)) == account.told  # nor in a conversion
    assert account.next_day(statement(position(units="11"), trades=trade("1", id="T2"))) == []


def test_every_field_checked_is_one_a_trade_can_not_be_read_without():
    for label, aliases in flex._TRADE_FIELDS.items():
        account = Connection(statement(position(), trades=trade("5", without=aliases)))
        assert english(account.told).endswith(f": {label}. This goes away with your next trade."), label
        assert account.state["openings"]["U1234567:default:1"]["quantity"] == "10", label  # the trade was dropped


def test_a_fixed_query_with_no_trades_since_does_not_hide_a_split():
    account = Connection(statement(position(), trades=trade("5", without=("conid",))))
    told = account.next_day(statement(position(units="40")))
    assert [n["kind"] for n in told] == ["query-to-fix", "position-changed"]


def test_another_query_ends_what_was_wrong_with_the_last_one():
    account = Connection(statement(position(), trades=trade("5", without=("conid",))))
    account.query_id = "456"
    assert account.sync() == []


def test_trades_that_now_come_from_statement_of_funds_end_it():
    account = Connection(statement(position(), trades=None, funds=fund()))
    funds = fund("T2", tradeQuantity="2", tradePrice="5")
    assert account.next_day(statement(position(units="12"), trades=None, funds=funds)) == []


def test_orders_whose_trades_came_from_statement_of_funds_are_not_told():
    orders = element("Order", {"conid": "1", "levelOfDetail": "ORDER"})
    assert Connection(statement(position(), trades=orders, funds=fund(tradeQuantity="2", tradePrice="5"))).told == []
    account = Connection(statement(position(), trades=orders, funds=fund()))
    assert account.told != []
    # A trade that still didn't sync shows no fix.
    assert account.next_day(statement(position(), funds=fund("T2"))) == account.told


def test_conversions_alone_do_not_tell_of_a_missing_field():
    fx = trade("100", conid="9", symbol="EUR.USD", assetCategory="CASH", without=("tradePrice",))
    assert Connection(statement(position(), trades=fx)).told == []


OPTION = {"multiplier": "100", "assetCategory": "OPT"}


def test_multiplier_is_asked_for_only_when_a_trade_needs_it():
    account = Connection(statement())
    no_multiplier = {"without": ("multiplier",), "assetCategory": "OPT"}
    told = account.next_day(statement(position(units="1", **OPTION), trades=trade("1", **no_multiplier)))
    assert ": Multiplier." in english(told)
    assert account.next_day(statement(position(units="2", **OPTION), trades=trade("1", id="T2", **OPTION))) == []
    # Sold out, in a query without Asset Class either: known from the last statement.
    sold = trade("-2", id="T3", without=("multiplier", "assetCategory"))
    assert ": Multiplier." in english(account.next_day(statement(trades=sold)))

    account = Connection(statement(position()))
    assert account.next_day(statement(position(units="15"), trades=trade("5", without=("multiplier",)))) == []


@pytest.mark.parametrize("changes", [
    {"assetCategory": "CASH"}, {"without": ("assetCategory",)}, {"assetCategory": ""},
])
def test_a_currency_conversion_is_no_position(changes):
    account = Connection(statement(position()))
    fx = trade("100", conid="9", id="FX", symbol="EUR.USD", **changes)
    assert account.next_day(statement(position(), trades=fx)) == []


# --- one account, several models ------------------------------------------------------


def test_a_trade_goes_to_the_position_of_its_model():
    account = Connection(statement(position(model="A"), position(model="B")))
    bought = statement(position(units="15", model="A"), position(model="B"), trades=trade("5", model="A"))
    assert account.next_day(bought) == []


def test_a_trade_that_does_not_say_which_of_several_models_asks_for_it():
    account = Connection(statement(position(model="A"), position(model="B")))
    bought = statement(position(units="15", model="A"), position(model="B"), trades=trade("5"))
    assert ": Model." in english(account.next_day(bought))


@pytest.mark.parametrize("held, sold", [({"model": "Core"}, {}), ({}, {"model": "Core"}), ({"model": "Core"},) * 2])
def test_a_sale_of_all_of_it_closes_the_position_it_was(held, sold):
    account = Connection(statement(position(**held)))
    (before,) = account.state["held"]
    assert account.next_day(statement(trades=trade("-10", **sold))) == []
    assert list(account.state["closed"]) == [before]


def test_trades_without_executions_are_told():
    account = Connection(statement(position(), trades=element("Order", {"conid": "1", "levelOfDetail": "ORDER"})))
    assert "without the Execution option" in english(account.told)
    assert account.next_day(statement(position(units="15"), trades=trade("5"))) == []


# --- a token that runs out ------------------------------------------------------------


def sync_token(day: str, expires: str | None, token: str = "token-one", state: dict | None = None) -> tuple[dict, list[dict]]:
    """A sync at midday on `day` that has no statement to ask for."""
    now = datetime.fromisoformat(f"{day}T12:00:00+00:00")
    config = {"query_id": "123", **({"token_expires": expires} if expires is not None else {})}
    kept = {"openings": {}, **(state or {}), "last_report_end": (now.date() - timedelta(days=1)).isoformat()}
    result = IbkrFlex(http=FakeIbkr(), now=lambda: now).sync(
        {"state": kept}, SimpleNamespace(secrets={"token": token}, config=config, securo={}))
    return json.loads(json.dumps(result["state"])), result["notifications"]


@pytest.mark.parametrize("day, told", [
    ("2027-01-16", False), ("2027-01-17", True), ("2027-01-31", True), ("2027-02-01", False),
])
def test_a_token_is_told_in_the_14_days_before_it_expires(day, told):
    found = sync_token(day, "2027-01-31")[1]
    assert bool(found) is told
    if told:
        assert [(n["kind"], n["key"], n["link"]) for n in found] == [("token-expiring", "token", {"connection": True})]
        assert "expires on 2027-01-31" in english(found)


@pytest.mark.parametrize("expires", [None, "", "  "])
def test_without_a_date_there_is_nothing_to_tell(expires):
    state, told = sync_token("2027-01-20", expires)
    assert told == [] and "token_expires" not in state


def test_a_new_token_with_its_new_date_ends_it():
    state, told = sync_token("2027-01-20", "2027-01-31")
    assert told
    state, told = sync_token("2027-01-21", "2028-01-20", "token-two", state)
    assert told == []
    assert sync_token("2028-01-10", "2028-01-20", "token-two", state)[1]


def test_a_date_that_was_there_with_the_token_before_asks_to_check_it():
    # Securo keeps a field left blank on reconnect, and doesn't say whether it was typed again.
    state, _ = sync_token("2027-01-20", "2027-01-31")
    for _ in range(2):  # and so it stays
        state, told = sync_token("2027-01-21", "2027-01-31", "token-two", state)
        assert "2027-01-31, was already there with your earlier" in english(told)
    assert "expires on" in english(sync_token("2027-01-21", "2027-01-31", "token-one", state)[1])
    assert "expires on" in english(sync_token("2027-01-22", "2027-02-02", "token-two", state)[1])


def test_a_date_that_passed_while_the_token_still_works_is_told_until_it_changes():
    def day(now: str, expires: str, state: dict, *report: tuple[int, bytes]) -> tuple[dict, list[dict]]:
        moment = datetime.fromisoformat(f"{now}T12:00:00+00:00")
        http = FakeIbkr(*([send_ok(), *report] if report else []))
        config = {"query_id": "123", "token_expires": expires}
        result = IbkrFlex(http=http, now=lambda: moment, fetch_kwargs={"sleep": lambda seconds: None}).sync(
            {"state": state}, SimpleNamespace(secrets=CONTEXT.secrets, config=config, securo={}))
        return json.loads(json.dumps(result["state"])), result["notifications"]

    state, told = day("2027-02-01", "2027-01-31", {}, statement(position()))
    assert told == []  # the day after: IBKR's timezone may still be on the day itself
    assert day("2027-02-01", "2027-01-31", state)[1] == []
    state, told = day("2027-02-02", "2027-01-31", state, statement(position()))
    assert "has passed, but your IBKR Flex token still worked" in english(told)
    state, again = day("2027-02-02", "2027-01-31", state)
    assert again == told
    assert day("2027-02-02", "2028-01-31", state)[1] == []


@pytest.mark.parametrize("none", ["none", "None"])
def test_none_drops_a_date(none):
    state, _ = sync_token("2027-01-20", "2027-01-31")
    state, told = sync_token("2027-01-21", none, state=state)
    assert told == [] and "token_expires" not in state


def test_the_state_does_not_hold_the_token():
    assert "token-one" not in json.dumps(sync_token("2027-01-20", "2027-01-31")[0])


@pytest.mark.parametrize("expires", ["31/01/2027", "2027-02-30", "in a year"])
def test_a_date_that_can_not_be_read_asks_for_a_right_one(expires):
    with pytest.raises(NeedsAuth, match="year-month-day") as raised:
        sync_token("2027-01-20", expires)
    assert raised.value.code == "token_expires_invalid"


# --- the reply Securo takes -----------------------------------------------------------


def test_a_sync_ibkr_is_not_ready_for_still_returns_what_holds():
    account = Connection(statement(position(), trades=None, funds=fund()))
    account.now += timedelta(days=1)
    clock = FakeClock()
    plugin = IbkrFlex(http=FakeIbkr(flex_error("1018")), now=lambda: account.now,
                      fetch_kwargs={"sleep": clock.sleep, "clock": clock, "now": lambda: account.now})
    result = plugin.sync({"state": account.state}, CONTEXT)
    assert result["data"] is None and result["notifications"] == account.told


def flat(tree: dict, prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for key, value in tree.items():
        out |= flat(value, f"{prefix}{key}.") if isinstance(value, dict) else {prefix + key: value}
    return out


def test_the_longest_texts_fit_and_come_in_every_language():
    long = "W" * 80
    account = Connection(statement(*(position(str(n), name=long) for n in range(120))))
    told = account.next_day(statement()) + sync_token("2027-01-20", "2027-01-31")[1]
    state, _ = sync_token("2027-01-20", "2027-01-31")
    told += sync_token("2027-01-20", "2027-01-31", "token-two", state)[1]
    state["token_expires"]["outlived"] = True
    told += notices.notifications(state, date(2027, 3, 1))
    account = Connection(statement(position(model="A"), position(model="B")))
    told += account.next_day(statement(trades='<Trade assetCategory="OPT"/>'))
    told += Connection(statement(trades=element("Order", {"conid": "1"}))).told
    account = Connection(statement(position(), trades=None, funds=fund()))
    told += account.told
    account = Connection(statement(position(name=long)))
    told += account.next_day(statement())
    assert len(told) == 8
    for notice in told:
        assert set(notice["text"]) == set(LOCALES) >= {"en", "pt-BR"}
        # Securo cuts at 300 characters, which would lose the names or the fields.
        assert all(len(text) <= 300 for text in notice["text"].values()), notice


@pytest.mark.parametrize("locale", sorted(set(LOCALES) - {"en"}))
def test_every_language_has_the_same_texts_and_placeholders_as_english(locale):
    def placeholders(tree: dict) -> dict[str, list[str]]:
        return {key: sorted(re.findall(r"\{\{(\w+)\}\}", text)) for key, text in flat(tree).items()}

    assert placeholders(LOCALES[locale]) == placeholders(LOCALES["en"])


def test_every_file_is_named_as_securo_takes_a_language():
    assert {path.stem for path in (ROOT / "securo_ibkr" / "locales").iterdir()} == set(LOCALES)


def test_the_code_uses_every_text_and_only_those():
    tree = ast.parse((ROOT / "securo_ibkr" / "notices.py").read_text(encoding="utf-8"))
    used = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and re.fullmatch(r"notifications(\.\w+)+", n.value)}
    assert used == set(flat(LOCALES["en"]))


def test_a_language_with_a_missing_or_wrong_text_is_left_out(monkeypatch):
    monkeypatch.setitem(i18n.LOCALES, "es", {"notifications": {"positionChanged": {"one": "{{nombre}}"}}})
    assert set(texts("notifications.positionChanged.one", names="X")) == {"en", "pt-BR"}
    assert set(texts("notifications.queryToFix.section")) == {"en", "pt-BR"}


def test_the_manifest_declares_what_a_sync_tells_and_asks_for_a_securo_that_takes_it():
    declared = {n["key"]: n["mode"] for n in MANIFEST["contributes"]["notifications"]}
    assert declared == {notices.TOKEN_EXPIRING: "condition", notices.QUERY_TO_FIX: "condition", notices.POSITION_CHANGED: "event"}
    # An older Securo refuses a manifest with notifications.
    assert tuple(map(int, MANIFEST["min_securo_version"].split("."))) >= (0, 30, 0)
