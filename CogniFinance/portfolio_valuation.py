# portfolio_valuation.py
# For CogniFinance -- mark holdings to market (market value, unrealized
# gain/loss) by joining an engine's holdings summary with stored prices.
#
# Kept OUT of the engines on purpose: the engines are about cost basis and
# the ledger, and stay free of prices (the same separation price_history.py
# and price_fetch.py were built around). This module only READS -- it never
# writes to the ledger, so a position's books stay at cost and net worth
# is untouched; this is a view, not an accounting entry.
#
# Honesty rules, because a portfolio total people rely on must not quietly
# lie:
#   * A holding with no price on file is NOT valued as zero. It is left out
#     of the totals and counted as "not valued", along with its cost.
#   * A price quoted in a foreign currency with no FX rate on file is the
#     same: shown, but left out of the totals, with the reason.
#   * A price that is old is still used, but flagged stale with its age.
#   * The currency a price was RECORDED in beats the holding's own
#     price-currency setting (a fact about that price beats a guess about
#     the symbol); the setting only covers prices stored without one.
#   * A closed position (no units held) is worth exactly zero and needs no
#     price, so it never counts as "unpriced".
#
# Works with any summary row that has `quantity_held` and
# `total_cost_basis`, plus an optional `price_currency`; `symbol_key` names
# the field holding the priced symbol ("symbol" for investments, "asset"
# for crypto), so the crypto tab can reuse it.

from datetime import date as _date
from decimal import Decimal, ROUND_HALF_UP
from typing import Callable, Dict, List, Optional

import price_history

ZERO = Decimal("0")
CENT = Decimal("0.01")
STALE_AFTER_DAYS = 7

# status values on each valued row
OK = "ok"                    # fully valued; counted in the totals
CLOSED = "closed"            # nothing held: worth zero, not counted as unpriced
NO_PRICE = "no_price"        # no price on file for the symbol
NO_FX_RATE = "no_fx_rate"    # priced in a foreign currency with no usable rate


def _days_between(earlier: str, later: str) -> Optional[int]:
    try:
        return (_date.fromisoformat(later) - _date.fromisoformat(earlier)).days
    except ValueError:
        return None


def value_holdings(gl, summary: List[dict], as_of: Optional[str] = None, symbol_key: str = "symbol",
                   price_lookup: Optional[Callable] = None,
                   stale_after_days: int = STALE_AFTER_DAYS) -> dict:
    """Value each summary row as of `as_of` (ISO date, default today).

    Returns {"rows": [...], "totals": {...}}. Each row is a copy of the
    summary row plus:
        price, price_date, price_currency   the price used (None if none); price_currency is
                                            the currency actually applied (None = base)
        price_currency_source               "price" | "holding" | None
        fx_rate                             quote currency -> base (1 for base)
        market_value, unrealized_gain       in base currency (None if not valued)
        unrealized_pct                      gain / cost x 100 (None if cost is 0)
        status                              OK / CLOSED / NO_PRICE / NO_FX_RATE
        stale_days, stale                   age of the price at `as_of`

    `price_lookup(symbol, as_of)` must return an object with `.date` and
    `.price` (or None); by default the latest stored price on or before
    `as_of`. Prices and FX rates are both taken "latest on or before
    as_of", so the figures describe one consistent date.
    """
    as_of = as_of or _date.today().isoformat()
    if price_lookup is None:
        price_lookup = lambda symbol, when: price_history.get_price_point_on(gl, symbol, when)
    base = gl.base_currency

    rows: List[dict] = []
    total_cost = total_value = ZERO
    valued = unvalued = closed = 0
    unvalued_cost = ZERO

    for src in summary:
        row = dict(src)
        qty = Decimal(row["quantity_held"])
        cost = Decimal(row["total_cost_basis"]).quantize(CENT, rounding=ROUND_HALF_UP)
        row.update({"price": None, "price_date": None, "fx_rate": None, "market_value": None,
                    "unrealized_gain": None, "unrealized_pct": None, "stale_days": None, "stale": False})
        holding_currency = row.get("price_currency")
        currency, currency_source = holding_currency, ("holding" if holding_currency else None)
        row["price_currency_source"] = currency_source

        if qty <= ZERO:
            row.update({"status": CLOSED, "market_value": ZERO, "unrealized_gain": ZERO})
            closed += 1
            rows.append(row)
            continue

        point = price_lookup(row[symbol_key], as_of)
        if point is None:
            row["status"] = NO_PRICE
            unvalued += 1
            unvalued_cost += cost
            rows.append(row)
            continue

        row["price"], row["price_date"] = point.price, point.date
        point_currency = getattr(point, "currency", None)
        if point_currency:
            currency, currency_source = point_currency, "price"
        elif not holding_currency:
            currency, currency_source = None, None
        row["price_currency"], row["price_currency_source"] = currency, currency_source
        age = _days_between(point.date, as_of)
        row["stale_days"] = age
        row["stale"] = age is not None and age > stale_after_days

        if not currency or currency == base:
            rate = Decimal(1)
        else:
            found = gl.get_fx_rate(currency, base, as_of)
            rate = found.rate if found is not None else None
        row["fx_rate"] = rate
        if rate is None:
            row["status"] = NO_FX_RATE
            unvalued += 1
            unvalued_cost += cost
            rows.append(row)
            continue

        value = (qty * point.price * rate).quantize(CENT, rounding=ROUND_HALF_UP)
        gain = value - cost
        row.update({
            "status": OK, "market_value": value, "unrealized_gain": gain,
            "unrealized_pct": (gain / cost * 100).quantize(CENT, rounding=ROUND_HALF_UP) if cost > ZERO else None,
        })
        valued += 1
        total_cost += cost
        total_value += value
        rows.append(row)

    total_gain = total_value - total_cost
    totals = {
        "as_of": as_of,
        "valued_count": valued,
        "unvalued_count": unvalued,
        "closed_count": closed,
        "cost_basis": total_cost,          # of the valued holdings only
        "market_value": total_value,
        "unrealized_gain": total_gain,
        "unrealized_pct": (total_gain / total_cost * 100).quantize(CENT, rounding=ROUND_HALF_UP)
        if total_cost > ZERO else None,
        "unvalued_cost_basis": unvalued_cost,   # cost of what is NOT in the figures above
    }
    return {"rows": rows, "totals": totals}
