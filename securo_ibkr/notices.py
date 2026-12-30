"""What a sync tells the person through Securo's notifications (D28, D30).

Only what a sync that worked would otherwise leave out in silence:

- `token-expiring` (a condition): the token runs out soon, by the date the
  person gave, or that date looks wrong. IBKR doesn't tell it.
- `query-to-fix` (a condition): the Flex Query leaves out what trades need, so
  they don't sync. Over once a statement shows the query was fixed, or the
  connection uses another query.
- `position-changed` (an event): a position's units changed with no trade to
  explain it. Its trades then no longer add up, so Securo keeps the ones it had
  and takes no later ones.

A statement is read once, but most syncs read none. So `track` keeps what a
statement showed in the state, and every sync returns all that holds
(`notifications`): a condition isn't ended by a sync that read nothing, and an
event Securo couldn't store is returned again. The words are in `locales/`.
"""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
from typing import Any

from securo_ibkr import i18n
from securo_ibkr.flex import ParsedReport, field_value, has_field, missing_trade_fields
from securo_ibkr.mapping import Holding, is_conversion

#: The manifest's `contributes.notifications` keys. Fixed once shipped: people's preferences are kept under them.
TOKEN_EXPIRING = "token-expiring"
QUERY_TO_FIX = "query-to-fix"
POSITION_CHANGED = "position-changed"
#: How long before the token expires the person is told. Securo asks again after a week.
TELL_BEFORE = timedelta(days=14)
#: How long an event is returned. Securo tells it once, and doesn't retry one it couldn't store.
TELL_FOR = timedelta(days=3)
#: Securo cuts a text at 300 characters, so only the first names are given, and not whole when long.
MAX_NAMES = 3
MAX_NAME = 24
#: Asset classes traded in contracts of several units, so a trade's size takes its multiplier.
_IN_CONTRACTS = {"OPT", "FOP", "FUT"}


def track_token(token: str, expires: date | None, today: date, worked: bool, state: dict[str, Any]) -> None:
    """Keep the token's expiry date in `state`, with a digest of the token it was given for (D30).

    Securo keeps a field left blank on reconnect, so the same date with another
    token may be left over from the old one. `worked` is whether IBKR just took
    the token: after the date, that shows the date is wrong.
    """
    if expires is None:
        state.pop("token_expires", None)
        return
    digest = sha256(token.encode()).hexdigest()[:16]
    known = state.get("token_expires") or {}
    if known.get("date") != expires.isoformat():
        known = {"token": digest}
    state["token_expires"] = {
        "date": expires.isoformat(),
        "token": known["token"],
        "left_over": known["token"] != digest,
        # A day of margin: IBKR doesn't say in which timezone a token expires.
        "outlived": bool(known.get("outlived")) or (worked and today > expires + timedelta(days=1)),
    }


def track_query(query_id: str, state: dict[str, Any]) -> None:
    """Forget what was wrong with a query the connection no longer uses."""
    if (state.get("query_to_fix") or {}).get("query", query_id) != query_id:
        state.pop("query_to_fix")


def track(
    report: ParsedReport, found: list[Holding], start: date, end: date, today: date, query_id: str, state: dict[str, Any]
) -> None:
    """Keep in `state` what this statement has to tell. Call it before `last_report_end` moves to `end`.

    `found` is the report's `mapping.holdings`.
    """
    held = state.get("held")
    to_fix = _query_to_fix(report, found, held or {})
    if to_fix is not None:
        state["query_to_fix"] = {**to_fix, "query": query_id}
    elif _shows_a_fix(report, found, (state.get("query_to_fix") or {}).get("problem")):
        state.pop("query_to_fix", None)

    # A trade that didn't sync would look like a change without one. Without a
    # Trades section, no trades to see is no proof that there were none.
    problem = (state.get("query_to_fix") or {}).get("problem")
    if to_fix is None and problem != "section":
        names = _changed_names(report, found, start, state)
        if names:
            state.setdefault("changed", []).append({
                "day": end.isoformat(),
                "until": (today + TELL_FOR).isoformat(),
                "names": [_short(name) for name in names[:MAX_NAMES]],
                "count": len(names),
            })
    state["held"] = {
        h.external_id: {"units": str(h.units), "multiplier": str(h.multiplier), "name": h.name[:255]}
        for h in found if h.units
    }


def notifications(state: dict[str, Any], today: date) -> list[dict[str, Any]]:
    """All that holds now, as Securo takes it. Forgets the events returned for long enough."""
    told = []
    expiry = state.get("token_expires")
    if expiry:
        text = _token_text(expiry, today)
        if text is not None:
            told.append(_notice(TOKEN_EXPIRING, "token", text))
    to_fix = state.get("query_to_fix")
    if to_fix:
        told.append(_notice(QUERY_TO_FIX, "trades", _query_text(to_fix)))
    changed = [c for c in state.get("changed") or [] if today.isoformat() < c["until"]]
    if changed:
        state["changed"] = changed
    else:
        state.pop("changed", None)
    for change in changed:
        names = ", ".join(change["names"])
        if change["count"] > len(change["names"]):
            names += f" (+{change['count'] - len(change['names'])})"
        text = (i18n.texts("notifications.positionChanged.one", names=names) if change["count"] == 1
                else i18n.texts("notifications.positionChanged.several", names=names))
        told.append(_notice(POSITION_CHANGED, change["day"], text))
    return told


def _notice(kind: str, key: str, text: dict[str, str]) -> dict[str, Any]:
    # Securo links to a connection, an account or a transaction, not to an asset.
    return {"kind": kind, "key": key, "text": text, "link": {"connection": True}}


def _token_text(expiry: dict[str, Any], today: date) -> dict[str, str] | None:
    day = expiry["date"]
    if expiry["outlived"]:
        return i18n.texts("notifications.tokenExpiring.outlived", date=day)
    if not today <= date.fromisoformat(day) <= today + TELL_BEFORE:
        return None
    if expiry["left_over"]:
        return i18n.texts("notifications.tokenExpiring.leftOver", date=day)
    return i18n.texts("notifications.tokenExpiring.soon", date=day)


def _query_text(to_fix: dict[str, Any]) -> dict[str, str]:
    if to_fix["problem"] == "section":
        return i18n.texts("notifications.queryToFix.section")
    if to_fix["problem"] == "level":
        return i18n.texts("notifications.queryToFix.level")
    return i18n.texts("notifications.queryToFix.fields", fields=", ".join(to_fix["fields"]))


# --- the query --------------------------------------------------------------------------


def _query_to_fix(report: ParsedReport, found: list[Holding], held: dict[str, Any]) -> dict[str, Any] | None:
    """What the query leaves out that kept this statement's trades from syncing, if anything did."""
    rows = [row for row in report.trades if not is_conversion(row)]
    if rows:
        missing = missing_trade_fields(rows) + _missing_for_some(rows, found, held)
        return {"problem": "fields", "fields": missing} if missing else None
    if report.trades:
        return None  # conversions only
    # Without executions, trades come from Statement of Funds, when its rows say enough.
    traded, unsynced = _fund_trades(report, found)
    if report.has_trades:
        others = any(not is_conversion(row) for row in report.other_trade_rows)
        return {"problem": "level"} if others and (unsynced or not traded) else None
    return {"problem": "section"} if unsynced else None


def _missing_for_some(rows: list[dict[str, str]], found: list[Holding], held: dict[str, Any]) -> list[str]:
    """The fields the query lacks that only some instruments' trades need, when one of those was traded."""
    positions = {h.external_id: str(h.multiplier) for h in found if h.position is not None}
    positions |= {key: old.get("multiplier", "1") for key, old in held.items() if key not in positions}
    multipliers: dict[str | None, list[str]] = {}
    for external_id, multiplier in positions.items():
        multipliers.setdefault(external_id.rsplit(":", 1)[1], []).append(multiplier)

    def in_contracts(row: dict[str, str]) -> bool:
        category = (field_value(row, "assetCategory", "assetClass") or "").upper()
        return category in _IN_CONTRACTS or any(Decimal(m) != 1 for m in multipliers.get(field_value(row, "conid"), []))

    missing = []
    if not any(has_field(row, "multiplier") for row in rows) and any(in_contracts(row) for row in rows):
        missing.append("Multiplier")
    # One instrument in several models: a trade doesn't say whose it is.
    if not any(has_field(row, "model") for row in rows) and any(
        len(multipliers.get(field_value(row, "conid"), [])) > 1 for row in rows
    ):
        missing.append("Model")
    return missing


def _fund_trades(report: ParsedReport, found: list[Holding]) -> tuple[bool, bool]:
    """Whether Statement of Funds has trades, and whether one of them didn't sync."""
    synced = {trade.external_id for holding in found for trade in holding.trades}
    ids = {
        f"trade:{trade_id}" for row in report.statement_funds
        if (trade_id := field_value(row, "tradeID", "tradeId")) and not is_conversion(row)
    }
    return bool(ids), bool(ids - synced)


def _shows_a_fix(report: ParsedReport, found: list[Holding], problem: str | None) -> bool:
    """Whether a statement with nothing wrong shows that `problem` was fixed, not just that nothing was traded."""
    if any(not is_conversion(row) for row in report.trades):
        return True
    if problem == "section" and report.has_trades:
        return True
    traded, unsynced = _fund_trades(report, found)
    return problem in {"section", "level"} and traded and not unsynced  # they now come from Statement of Funds


# --- the positions ----------------------------------------------------------------------


def _changed_names(report: ParsedReport, found: list[Holding], start: date, state: dict[str, Any]) -> list[str]:
    """The names of the positions this statement's trades don't explain, each once."""
    held, last = state.get("held"), state.get("last_report_end")
    if not last:
        names = [h.name for h in found if _unexplained_at_first(h)]
    elif held is None or start > date.fromisoformat(last) + timedelta(days=1):
        return []  # a state from 0.4, or days no statement covered: nothing to compare with
    elif held and not any(key.startswith(f"{report.account_id}:") for key in held):
        return []  # the query is now another account's
    else:
        says_short = any(has_field(row, "openCloseIndicator") for row in report.trades)
        now = {h.external_id: h for h in found}
        names = [h.name for key, h in now.items() if _unexplained(held.get(key), h, says_short)]
        names += [old["name"] for key, old in held.items() if key not in now and Decimal(old["units"]) > 0]
    # A corporate action can move a position to another conid under the same name.
    return list(dict.fromkeys(names))


def _unexplained(old: dict[str, Any] | None, holding: Holding, says_short: bool) -> bool:
    before = Decimal(old["units"]) if old else Decimal("0")
    if before < 0 or holding.is_short:
        return False  # a short has no trades in Securo to fall behind (D17)
    net, lowest = _replay(holding)
    if not says_short and before + lowest < 0:
        return False  # it sold more than it had: a short the query doesn't name as one
    return _differ(before + net, holding.units, holding)


def _unexplained_at_first(holding: Holding) -> bool:
    """Whether the first statement's trades miss the position even with its opening buy (D21)."""
    if holding.is_short:
        return False
    net, lowest = _replay(holding)
    opening = max(holding.units - net, -lowest, Decimal("0"))
    return _differ(opening + net, holding.units, holding)


def _replay(holding: Holding) -> tuple[Decimal, Decimal]:
    """What the trades add to the position, and the lowest they take it on the way."""
    net = lowest = Decimal("0")
    for trade in sorted(holding.trades, key=lambda t: (t.date, t.kind != "buy")):
        net += trade.quantity if trade.kind == "buy" else -trade.quantity
        lowest = min(lowest, net)
    return net, lowest


def _differ(expected: Decimal, units: Decimal, holding: Holding) -> bool:
    """Beyond the rounding Securo allows when it checks a position's trades."""
    largest = max([abs(units), *(t.quantity for t in holding.trades)])
    return abs(units - expected) > max(Decimal("0.0001"), largest * Decimal("0.000001"))


def _short(name: str) -> str:
    return name if len(name) <= MAX_NAME else name[: MAX_NAME - 1].rstrip() + "…"
