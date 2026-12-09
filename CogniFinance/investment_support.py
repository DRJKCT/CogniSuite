# investment_support.py
# For CogniFinance -- logic the Pro and Simple Investments/Crypto screens
# share. No PyQt6 in here, on purpose: everything is plain Python that can be
# tested without a window, and neither screen owns it.
#
# Why it exists: the two screens each carried their own copy of the CSV
# posters (the functions that turn one parsed CSV row into an engine call) and
# of small helpers for parsing numbers and wording valuations. Copies drift:
# a fix lands in one and not the other. Each of those now lives here once.
#
# What is NOT shared, deliberately: sentences that tell the person where to go
# instead ("use the Sell box" / "use Sell"). Those name a control on one
# particular screen, so each screen supplies its own through the *Messages
# classes below. They have no defaults, so a screen can't silently inherit
# another screen's wording.
#
# Nothing here decides what is stored. Every write goes through
# InvestmentEngine or CryptoEngine exactly as before; this module only decides
# WHICH engine call a CSV row turns into.

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Callable, List, NamedTuple, Optional, Tuple

import portfolio_valuation
from ledger import REPORT_LINE_METADATA

ZERO = Decimal("0.00")
CENT = Decimal("0.01")
DASH = "\u2014"

# A poster takes one parsed CSV row and returns (ok, message), the same shape
# as every engine write.
Poster = Callable[..., Tuple[bool, str]]


# ---------------------------------------------------------------------
# What an action reports (shared by the forms and by screens that call the
# logic below directly)
# ---------------------------------------------------------------------

OK = "ok"                # the engine accepted it
INVALID = "invalid"      # something typed isn't usable (message names the field)
REFUSED = "refused"      # the engine, or a missing choice, said no (message says why)
CANCELLED = "cancelled"  # the person backed out: record nothing, say nothing
NO_CHANGE = "no_change"  # nothing to do, and that is not an error ("already X")
CONFIRM = "confirm"      # needs a yes first: `title` and `message` are the question


class FormResult(NamedTuple):
    outcome: str
    message: str = ""
    title: str = ""      # a heading for the host to use with CONFIRM (and some refusals)

    @property
    def ok(self) -> bool:
        return self.outcome == OK


def from_engine(result: Tuple[bool, str]) -> FormResult:
    ok, msg = result
    return FormResult(OK if ok else REFUSED, msg)


def run_with_confirmation(action: Callable[[bool], FormResult], ask: Callable[[str, str], bool]) -> FormResult:
    """Run `action(confirmed)`. If it answers CONFIRM, put the question to
    `ask(title, text)`; on yes run it again with confirmed=True, on no report
    CANCELLED. Nothing is changed until the answer is yes, because an action
    only touches the engine once it has been told it is confirmed."""
    result = action(False)
    if result.outcome == CONFIRM:
        if not ask(result.title, result.message):
            return FormResult(CANCELLED)
        result = action(True)
    return result


def save_brokerage_account(engine, name: str, tax_status: str, confirmed: bool = False) -> FormResult:
    """Add a brokerage account, or change an existing one's tax status.
    Changing a status asks first (it changes how the account's gains are
    reported); entering the status it already has is NO_CHANGE."""
    name = (name or "").strip()
    if not name:
        return FormResult(INVALID, "Account name is required.")
    existing = engine.get_investment_account(name)
    if existing is None:
        return from_engine(engine.add_investment_account(name, tax_status))
    if existing.tax_status == tax_status:
        return FormResult(NO_CHANGE, f"'{existing.name}' is already {tax_status}.")
    if not confirmed:
        return FormResult(
            CONFIRM,
            f"Change '{existing.name}' from {existing.tax_status} to {tax_status}?\n\n"
            "This changes how its gains are reported. No recorded transactions, "
            "lots or cost basis are affected.",
            title="Change tax status?")
    return from_engine(engine.set_investment_account_tax_status(existing.name, tax_status))


# ---------------------------------------------------------------------
# Small helpers both screens used to carry copies of
# ---------------------------------------------------------------------

def decimal_from_field(text: str, field_name: str) -> Decimal:
    """Parse a typed number (commas allowed). ValueError names the field."""
    text = (text or "").strip().replace(",", "")
    if not text:
        raise ValueError(f"{field_name} is required.")
    try:
        value = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"{field_name} must be a number.")
    return value


def fmt_qty(value: Decimal) -> str:
    """A quantity without trailing zeros or exponent (12.00 -> '12', 0.50 -> '0.5')."""
    text = format(value.normalize(), "f")
    return "0" if text in ("-0", "") else text


UNIT_COST_PLACES = Decimal("0.0001")
TINY_UNIT_COST = Decimal("0.01")
TINY_UNIT_COST_PLACES = Decimal("0.00000001")


def fmt_unit_cost(value: Decimal) -> str:
    """A cost per unit for display: rounded to 4 decimals, trailing zeros dropped
    (20000.0000 -> '20000', 23336.666... -> '23336.6667'). An average cost is a
    division and can run to dozens of digits; this is for reading, never for
    arithmetic. A cost below 0.01 (a cheap token) keeps 8 decimals instead, so it
    never reads as 0."""
    value = Decimal(value)
    places = TINY_UNIT_COST_PLACES if ZERO < abs(value) < TINY_UNIT_COST else UNIT_COST_PLACES
    return fmt_qty(value.quantize(places, rounding=ROUND_HALF_UP))


def report_lines_for(subcategory: str) -> List[str]:
    """Asset report lines that belong to one subcategory (e.g. the investment
    lines offered when adding a holding)."""
    return [rl for rl, (acc_type, subcat) in REPORT_LINE_METADATA.items()
            if acc_type == "Asset" and subcat == subcategory]


# ---------------------------------------------------------------------
# CSV posters
# ---------------------------------------------------------------------

@dataclass(frozen=True)
class InvestmentPosterMessages:
    """The screen-specific wording an investment poster needs.

    specific_lots_sell: shown when a CSV tries to sell a SPECIFIC-method
        holding (a CSV can't say which lots). A full sentence, with
        '{symbol}' where the holding's symbol goes, that also tells the
        person where to record the sale instead.
    """
    specific_lots_sell: str


@dataclass(frozen=True)
class CryptoPosterMessages:
    """The screen-specific wording a crypto poster needs.

    transfer_rows: shown for transfer_in / transfer_out rows (a single CSV
        row has no counterpart wallet). A full sentence that also tells the
        person where to record a transfer instead.
    """
    transfer_rows: str


def build_investment_poster(engine, *, brokerage: str, cash_account: str, report_line: str, method: str,
                            dividend_type: str, messages: InvestmentPosterMessages) -> Poster:
    """The function the CSV importer calls once per row for investments.

    A new symbol is added to `brokerage` on first sight, using `report_line`
    and `method`. Splits are the exception: you can't split shares you were
    never recorded as holding, so the engine reports an unknown symbol.
    """
    def poster(row):
        if row.action in ("staking", "reward", "airdrop"):
            return False, f"'{row.action}' rows aren't supported for investment CSV import (crypto only)."
        if row.action == "split":
            return engine.record_stock_split(row.symbol, row.date, row.split_new, row.split_old,
                                             investment_account=brokerage)
        if engine.get_holding(row.symbol, brokerage) is None:
            ok, msg = engine.add_holding(
                row.symbol, engine.default_ledger_account_name(row.symbol, brokerage), report_line,
                cost_basis_method=method, investment_account=brokerage,
            )
            if not ok:
                return ok, msg
        if row.action == "buy":
            return engine.buy(row.symbol, row.date, row.quantity, row.price, cash_account, fees=row.fee,
                              investment_account=brokerage)
        if row.action == "sell":
            held = engine.get_holding(row.symbol, brokerage)
            if held is not None and held.cost_basis_method == "SPECIFIC":
                return False, messages.specific_lots_sell.format(symbol=row.symbol)
            return engine.sell(row.symbol, row.date, row.quantity, row.price, cash_account, fees=row.fee,
                               investment_account=brokerage)
        if row.action == "dividend":
            return engine.record_distribution(row.symbol, row.date, row.price, cash_account,
                                              dist_type=dividend_type, withholding_tax=row.withholding,
                                              investment_account=brokerage)
        if row.action in ("interest", "capital_gain_distribution"):
            return engine.record_distribution(row.symbol, row.date, row.price, cash_account,
                                              dist_type=row.action, withholding_tax=row.withholding,
                                              investment_account=brokerage)
        if row.action == "roc":
            return engine.record_return_of_capital(row.symbol, row.date, row.price, cash_account,
                                                   investment_account=brokerage)
        if row.action == "drip":
            return engine.record_dividend_reinvestment(row.symbol, row.date, row.amount, row.quantity,
                                                       investment_account=brokerage,
                                                       dist_type=dividend_type, withholding_tax=row.withholding)
        return False, f"'{row.action}' rows aren't supported for investment CSV import yet."

    return poster


def build_crypto_poster(engine, *, wallet: str, cash_account: str, report_line: str, method: str,
                        messages: CryptoPosterMessages) -> Poster:
    """The function the CSV importer calls once per row for crypto. A new
    asset is added to `wallet` on first sight. Staking, reward and airdrop
    rows take their price as the fair market value per unit."""
    def poster(row):
        if row.action in ("transfer_in", "transfer_out"):
            return False, messages.transfer_rows
        if row.action in ("drip", "split", "interest", "roc", "capital_gain_distribution"):
            return False, f"'{row.action}' rows aren't supported for crypto CSV import."
        if engine.get_holding(row.symbol, wallet) is None:
            account_name = f"Crypto: {row.symbol} ({wallet})"
            ok, msg = engine.add_holding(row.symbol, wallet, account_name, report_line, cost_basis_method=method)
            if not ok:
                return ok, msg
        if row.action == "buy":
            return engine.buy(row.symbol, wallet, row.date, row.quantity, row.price, cash_account, fees=row.fee)
        if row.action == "sell":
            return engine.sell(row.symbol, wallet, row.date, row.quantity, row.price, cash_account, fees=row.fee)
        if row.action in ("staking", "reward", "airdrop"):
            return engine.record_staking_reward(row.symbol, wallet, row.date, row.quantity, row.price,
                                                kind=row.action)
        return False, f"'{row.action}' rows aren't supported for crypto CSV import yet."

    return poster


# ---------------------------------------------------------------------
# Valuation wording (the figures come from portfolio_valuation.value_holdings)
# ---------------------------------------------------------------------

# How a cell should look, without saying how a toolkit draws it.
TONE_STALE = "stale"     # an old price
TONE_GAIN = "gain"       # unrealized gain
TONE_LOSS = "loss"       # unrealized loss
TONE_MUTED = "muted"     # de-emphasised: a sheltered account, or something permanently denied
TONE_PENDING = "pending" # needs doing (a superficial loss still to add to cost base)
TONE_DONE = "done"       # dealt with
TONE_REVIEW = "review"   # needs a person to look


class Cell(NamedTuple):
    text: str
    tooltip: str = ""
    tone: Optional[str] = None


class ValuationCells(NamedTuple):
    """The five valuation cells of one holdings row, in column order."""
    price: Cell
    price_date: Cell
    market_value: Cell
    unrealized: Cell
    unrealized_pct: Cell


def valuation_cells(row: dict, base: str) -> ValuationCells:
    """Last Price, Price Date, Market Value, Unrealized and Unrealized % for
    one value_holdings() row, with tooltips explaining anything unusual (a
    foreign quote, a stale price, a missing price or exchange rate)."""
    status = row["status"]
    currency = row.get("price_currency")
    source = row.get("price_currency_source")

    price_text = DASH if row["price"] is None else f"{row['price']}" + (f" {currency}" if currency else "")
    price_tip = ""
    if currency and source == "price":
        price_tip = f"Quoted in {currency} (recorded with the price)."
    elif currency and source == "holding":
        price_tip = f"Quoted in {currency} (this holding's price-currency setting)."

    date_tip, date_tone = "", None
    if row["stale"]:
        date_tone = TONE_STALE
        date_tip = f"This price is {row['stale_days']} days old."

    value_text = gain_text = pct_text = DASH
    value_tip = ""
    if status in (portfolio_valuation.OK, portfolio_valuation.CLOSED):
        value_text, gain_text = str(row["market_value"]), str(row["unrealized_gain"])
        if row["unrealized_pct"] is not None:
            pct_text = f"{row['unrealized_pct']}%"
        if status == portfolio_valuation.OK and currency:
            value_tip = (f"{row['quantity_held']} x {row['price']} {currency} x {row['fx_rate']} "
                         f"= {row['market_value']} {base}")
    elif status == portfolio_valuation.NO_PRICE:
        value_tip = "No price on file for this symbol \u2014 import prices or use Refresh Prices."
    elif status == portfolio_valuation.NO_FX_RATE:
        value_tip = f"No {currency}->{base} exchange rate on file, so this can't be converted."

    gain_tone = None
    if status == portfolio_valuation.OK and row["unrealized_gain"] != ZERO:
        gain_tone = TONE_LOSS if row["unrealized_gain"] < ZERO else TONE_GAIN

    return ValuationCells(
        price=Cell(price_text, price_tip),
        price_date=Cell(row["price_date"] or DASH, date_tip, date_tone),
        market_value=Cell(value_text, value_tip),
        unrealized=Cell(gain_text, "", gain_tone),
        unrealized_pct=Cell(pct_text, "", gain_tone),
    )


def valuation_total_text(totals: dict, row_count: int) -> str:
    """The one-line portfolio total shown under a holdings table."""
    if row_count == 0:
        return "No holdings yet."
    valued, unvalued = totals["valued_count"], totals["unvalued_count"]
    if valued:
        pct = f" ({totals['unrealized_pct']}%)" if totals["unrealized_pct"] is not None else ""
        text = (f"{valued} holding(s) valued as of {totals['as_of']}: cost {totals['cost_basis']}, "
                f"market value {totals['market_value']}, unrealized {totals['unrealized_gain']}{pct}")
    else:
        text = "No holdings could be valued"
    if unvalued:
        text += (f" \u2014 {unvalued} holding(s) not valued (no price or exchange rate; "
                 f"cost {totals['unvalued_cost_basis']})")
    return text


# ---------------------------------------------------------------------
# Table rows: what each read-only table says, as plain data
# ---------------------------------------------------------------------
# A row is a dict of column key -> Cell (see Cell above), so a screen picks the
# columns it shows and the headers it wants, and neither the wording nor the
# tooltips can differ between screens. `key` data (a realized-sale id, an
# affiliated-purchase id) travels in the row's "_key" entry.

from datetime import date as _date    # noqa: E402  (grouped with the code that uses it)

SHELTERED = "sheltered"
EM_DASH = "\u2014"


def parse_iso_date(text: str) -> Optional[str]:
    """The date if `text` is a valid YYYY-MM-DD, else None (so a half-typed
    filter is ignored rather than filtering on junk)."""
    text = (text or "").strip()
    if not text:
        return None
    try:
        _date.fromisoformat(text)
    except ValueError:
        return None
    return text


def holdings_row(row: dict, base: str) -> dict:
    """One value_holdings() row as cells: symbol, account, qty, avg_cost,
    cost_basis, last_price, price_date, market_value, unrealized,
    unrealized_pct, method, tax_status."""
    sheltered = row["tax_status"] == SHELTERED
    val = valuation_cells(row, base)
    return {
        "symbol": Cell(row["symbol"]),
        "account": Cell(row["investment_account"], tone=TONE_MUTED if sheltered else None),
        "qty": Cell(str(row["quantity_held"])),
        "avg_cost": Cell(str(row["average_cost_per_unit"])),
        "cost_basis": Cell(str(row["total_cost_basis"])),
        "last_price": val.price,
        "price_date": val.price_date,
        "market_value": val.market_value,
        "unrealized": val.unrealized,
        "unrealized_pct": val.unrealized_pct,
        "method": Cell(row["cost_basis_method"]),
        "tax_status": Cell(row["tax_status"], tone=TONE_MUTED if sheltered else None),
    }


def realized_row(row: dict) -> dict:
    """One get_realized_gains(include_lots=True) row as cells: symbol, account,
    acquired (with the lot-by-lot detail as its tooltip), sold, quantity,
    cost_basis, proceeds, gain."""
    n = row["lot_count"]
    if row["kind"] == "roc_excess":
        acquired = EM_DASH
        tip = "Return of capital exceeded the remaining cost basis; the excess is a deemed capital gain."
    elif n == 0:
        acquired = EM_DASH
        tip = "Lot detail wasn't recorded for this sale (it was made before lot tracking was added)."
    elif row["pooled"]:
        lot = row["lots"][0]
        acquired = "Pooled (ACB)"
        tip = (f"Average-cost sale: {lot['quantity']} units from one pooled lot, cost {lot['cost_basis']}, "
               f"proceeds {lot['proceeds']}, gain {lot['realized_gain']}.\n"
               "An average has no acquisition date.")
    else:
        first, last = row["acquired_first"], row["acquired_last"]
        if first != last:
            acquired = f"Various ({n} lots)"
        else:
            acquired = first if n == 1 else f"{first} ({n} lots)"
        tip = "\n".join(
            f"{lot['date_acquired']}: {lot['quantity']} units, cost {lot['cost_basis']}, "
            f"proceeds {lot['proceeds']}, gain {lot['realized_gain']}"
            for lot in row["lots"]
        )
    return {
        "symbol": Cell(row["symbol"]),
        "account": Cell(row["investment_account"], tone=TONE_MUTED if row["tax_status"] == SHELTERED else None),
        "acquired": Cell(acquired, tip),
        "sold": Cell(row["date"]),
        "quantity": Cell(EM_DASH if row["kind"] == "roc_excess" else str(row["quantity"])),
        "cost_basis": Cell(str(row["cost_basis"])),
        "proceeds": Cell(str(row["proceeds"])),
        "gain": Cell(str(row["realized_gain"]), tone=TONE_LOSS if row["realized_gain"] < ZERO else None),
    }


def realized_footer(realized: List[dict], money=str) -> str:
    """'N sale(s) shown -- total realized: X', formatted by `money` (a screen
    may format money its own way)."""
    if not realized:
        return "No realized sales to show."
    total = sum((r["realized_gain"] for r in realized), ZERO)
    return f"{len(realized)} sale(s) shown \u2014 total realized: {money(total)}"


def _cents(value) -> str:
    return str(Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP))


def crypto_holdings_row(row: dict, base: str) -> dict:
    """One value_holdings(..., symbol_key="asset") row for a crypto holding as
    cells: asset, wallet, qty, avg_cost, cost_basis, last_price, price_date,
    market_value, unrealized, unrealized_pct, method. The average cost is shown to
    4 decimals (see fmt_unit_cost); the engine's own figure is untouched."""
    val = valuation_cells(row, base)
    return {
        "asset": Cell(row["asset"]),
        "wallet": Cell(row["wallet"]),
        "qty": Cell(fmt_qty(row["quantity_held"])),
        "avg_cost": Cell(fmt_unit_cost(row["average_cost_per_unit"])),
        "cost_basis": Cell(_cents(row["total_cost_basis"])),
        "last_price": val.price,
        "price_date": val.price_date,
        "market_value": val.market_value,
        "unrealized": val.unrealized,
        "unrealized_pct": val.unrealized_pct,
        "method": Cell(row["cost_basis_method"]),
    }


def crypto_realized_row(row: dict) -> dict:
    """One CryptoEngine.get_realized_gains() row as cells: asset, wallet, date,
    quantity, cost_basis, proceeds, gain (a loss is toned)."""
    return {
        "asset": Cell(row["asset"]),
        "wallet": Cell(row["wallet"]),
        "date": Cell(row["date"]),
        "quantity": Cell(fmt_qty(row["quantity"])),
        "cost_basis": Cell(_cents(row["cost_basis"])),
        "proceeds": Cell(_cents(row["proceeds"])),
        "gain": Cell(_cents(row["realized_gain"]), tone=TONE_LOSS if row["realized_gain"] < ZERO else None),
    }


def crypto_realized_footer(realized: List[dict], money=str) -> str:
    """Like realized_footer, but each gain is rounded to the cent before adding,
    so the total agrees with the rows above it (the engine keeps more places)."""
    if not realized:
        return "No realized sales to show."
    total = sum((Decimal(r["realized_gain"]).quantize(CENT, rounding=ROUND_HALF_UP) for r in realized), ZERO)
    return f"{len(realized)} sale(s) shown \u2014 total realized: {money(total)}"


def distribution_row(d: dict) -> dict:
    """One get_distributions() row as cells: date, symbol, account, type,
    gross, withholding, net, basis_reduction, gain (the last two only for a
    return of capital)."""
    from investment_engine import RETURN_OF_CAPITAL      # imported late: this module stays light
    is_roc = d["dist_type"] == RETURN_OF_CAPITAL
    return {
        "date": Cell(d["date"]),
        "symbol": Cell(d["symbol"]),
        "account": Cell(d["investment_account"], tone=TONE_MUTED if d["tax_status"] == SHELTERED else None),
        "type": Cell(d["label"] + (" (reinvested)" if d["reinvested"] else "")),
        "gross": Cell(str(d["gross_amount"])),
        "withholding": Cell(str(d["withholding_tax"])),
        "net": Cell(str(d["net_amount"])),
        "basis_reduction": Cell(str(d["basis_reduction"]) if is_roc else EM_DASH),
        "gain": Cell(str(d["excess_gain"]) if is_roc else EM_DASH),
    }


def distributions_footer(rows: List[dict]) -> str:
    """The one-line total under the distributions table (rows are as the engine
    returns them; the screen shows them newest first)."""
    from investment_engine import RETURN_OF_CAPITAL
    if not rows:
        return "No distributions recorded."
    income = [d for d in rows if d["dist_type"] != RETURN_OF_CAPITAL]
    return (f"{len(rows)} entr{'y' if len(rows) == 1 else 'ies'} \u2014 income (gross) "
            f"{sum((d['gross_amount'] for d in income), ZERO)}, withholding "
            f"{sum((d['withholding_tax'] for d in rows), ZERO)}")


SUPERFICIAL_STATUS_TEXT = {"pending": "Add to cost base", "applied": "Added", "permanent": "Permanently denied",
                           "review": "Review needed"}
SUPERFICIAL_STATUS_TONE = {"pending": TONE_PENDING, "applied": TONE_DONE, "permanent": TONE_MUTED,
                           "review": TONE_REVIEW}


def superficial_row(row: dict) -> dict:
    """One analyze_superficial_losses() row as cells: sold, symbol, account,
    loss, counts (sold / bought / held), denied, added, pending, permanent,
    status (with where the denied loss goes as its tooltip). `_key` is the
    realized-sale id."""
    where = "; ".join(
        f"{t['amount']} -> " + ("an affiliated person" if t["kind"] == "affiliated"
                                else f"{t['investment_account']} ({'taxable' if t['taxable'] else 'sheltered'})"
                                if t["investment_account"] else "other units")
        for t in row["targets"]
    )
    tip = (f"Window {row['window_start']} to {row['window_end']} (sold {fmt_qty(row['sold'])}, bought in the "
           f"window {fmt_qty(row['acquired'])}, held at the end {fmt_qty(row['held_at_end'])}). Goes to: {where}."
           + ("\n" + "\n".join(row["review_reasons"]) if row["review_reasons"] else ""))
    return {
        "_key": row["realized_id"],
        "sold": Cell(row["sale_date"]),
        "symbol": Cell(row["symbol"]),
        "account": Cell(row["investment_account"]),
        "loss": Cell(str(row["loss"])),
        "counts": Cell(f"{fmt_qty(row['sold'])} / {fmt_qty(row['acquired'])} / {fmt_qty(row['held_at_end'])}"),
        "denied": Cell(str(row["denied"])),
        "added": Cell(str(row["applied"])),
        "pending": Cell(str(row["pending"])),
        "permanent": Cell(str(row["permanent"])),
        "status": Cell(SUPERFICIAL_STATUS_TEXT[row["status"]] + ("" if row["reliable"] else " (history incomplete)"),
                       tip, SUPERFICIAL_STATUS_TONE[row["status"]]),
    }


def superficial_footer(rows: List[dict]) -> str:
    pending = [x for x in rows if x["status"] in ("pending", "review")]
    if pending:
        return f"{len(pending)} superficial loss(es) need attention."
    return "No superficial losses." if not rows else "All superficial losses are dealt with."


def superficial_attention_keys(rows: List[dict]) -> set:
    """What currently needs attention, as (sale id, denied amount) pairs, so a
    screen can tell when a NEW superficial loss has appeared."""
    return {(x["realized_id"], str(x["denied"])) for x in rows if x["status"] in ("pending", "review")}


def new_superficial_message(rows: List[dict], seen: set) -> Optional[str]:
    """The notice to show when a superficial loss needing attention has
    appeared that isn't in `seen`, or None."""
    new = [x for x in rows if x["status"] in ("pending", "review")
           and (x["realized_id"], str(x["denied"])) not in seen]
    if not new:
        return None
    names = ", ".join(sorted({f"{x['symbol']} (sold {x['sale_date']})" for x in new}))
    return (f"Part of a loss on {names} is now denied under the superficial loss rule because the same "
            f"security was bought within 30 days. See the Superficial Losses table below; the denied "
            f"amount is left out of your taxes until you add it to the replacement cost base.")


def apply_superficial_loss(engine, rows: List[dict], realized_id, confirmed: bool = False) -> FormResult:
    """Add a denied loss to the cost base of its replacement units. When the
    recorded history for the symbol doesn't fully add up, ask first (the
    figures are a best estimate); nothing is changed until confirmed."""
    row = next((r for r in rows if r["realized_id"] == realized_id), None)
    force = False
    if row is not None and not row["reliable"]:
        if not confirmed:
            return FormResult(
                CONFIRM,
                "The recorded history for this symbol doesn't fully add up:\n\n" + "\n".join(row["review_reasons"])
                + "\n\nThe amounts below are a best estimate. Add the loss to the cost base anyway?",
                title="History may be incomplete")
        force = True
    return from_engine(engine.apply_superficial_loss(realized_id, force=force))


def affiliated_row(entry: dict) -> dict:
    """One list_affiliated_acquisitions() entry as cells: date, symbol, units,
    note. `_key` is the purchase id."""
    return {
        "_key": entry["id"],
        "date": Cell(entry["date"]),
        "symbol": Cell(entry["symbol"]),
        "units": Cell(fmt_qty(entry["quantity"])),
        "note": Cell(entry["note"]),
    }


def lot_row(lot, pooled: bool = False) -> dict:
    """One open lot (a lot_matcher.Lot) as cells: acquired, quantity, cost_unit,
    cost_basis. An average-cost (ACB) position keeps ONE pooled lot, whose stored
    date is only when it was last added to, not an acquisition date; `pooled`
    (or the pool's own id) says so instead of showing a misleading date."""
    from lot_matcher import POOL_LOT_ID                  # imported late: this module stays light
    pooled = pooled or str(lot.id) == POOL_LOT_ID
    return {
        "acquired": (Cell("Pooled (ACB)", f"An average has no acquisition date. Last added to on {lot.date_acquired}.")
                     if pooled else Cell(lot.date_acquired)),
        "quantity": Cell(fmt_qty(lot.quantity)),
        "cost_unit": Cell(f"{lot.cost_basis_per_unit:.4f}"),
        "cost_basis": Cell(str((lot.quantity * lot.cost_basis_per_unit).quantize(CENT, rounding=ROUND_HALF_UP))),
    }


def lots_footer(lots) -> str:
    if not lots:
        return "No open lots."
    units = sum((l.quantity for l in lots), ZERO)
    cost = sum(((l.quantity * l.cost_basis_per_unit).quantize(CENT, rounding=ROUND_HALF_UP) for l in lots), ZERO)
    return f"{len(lots)} open lot(s) \u2014 {fmt_qty(units)} units, cost {cost}"
