# csv_posters.py v1.0
# For CogniFinance -- Investment & Crypto modules
#
# Poster closures for csv_transaction_import.CSVImportThread. A poster takes
# one ParsedTransactionRow and applies it through the engine, returning
# (ok, message) -- the same convention as the engines' own methods.
#
#   poster = make_investment_poster(engine, cash_account, ...)
#   poster = make_crypto_poster(engine, cash_account, wallet_name, ...)
#   CSVImportThread(path, mapping, poster)
#
# Multi-currency rules (the point of this module):
#   * The engines take price/fees/amounts in the CASH ACCOUNT's own currency.
#     A row's `currency` (from the optional Currency column) therefore picks
#     the cash account: cash_accounts_by_currency[row.currency] first, then
#     the default cash account if it is in that currency. If neither matches,
#     the row is refused -- a trade is never silently posted to an account of
#     a different currency.
#   * A row with no currency uses the default cash account, exactly as an
#     importer without currency support always did.
#   * row.fx_rate (base units per 1 unit of row.currency) is passed to the
#     engine only together with a currency, and is ignored for a base-currency
#     row. A rate with no currency is refused as ambiguous.
#   * Rows with no cash leg (reinvested dividends, staking/reward income) pass
#     the row's currency and rate straight to the engine, which converts them.
#   * With no rate in the row, the engine uses the ledger's rate table (nearest
#     rate on or before the row's date); a missing rate refuses that row only.

from decimal import Decimal
from typing import Callable, Dict, Optional, Tuple

from csv_transaction_import import ParsedTransactionRow

PosterFn = Callable[[ParsedTransactionRow], Tuple[bool, str]]

ZERO = Decimal("0")


class _RowError(ValueError):
    """A problem with one row; becomes (False, message)."""


def _need(value, label: str, row: ParsedTransactionRow, positive: bool = True):
    if value is None:
        raise _RowError(f"A {row.action} row needs a {label}.")
    if positive and value <= ZERO:
        raise _RowError(f"The {label} must be greater than zero.")
    return value


def _normalize_map(cash_accounts_by_currency: Optional[Dict[str, str]]) -> Dict[str, str]:
    return {str(k).strip().upper(): v for k, v in (cash_accounts_by_currency or {}).items()}


def _resolve_cash(engine, row: ParsedTransactionRow, default_cash: str,
                  by_currency: Dict[str, str]) -> Tuple[str, Optional[Decimal]]:
    """(cash_account, fx_rate_to_pass) for a row with a cash leg."""
    gl = engine.gl
    if row.currency is None:
        if row.fx_rate is not None:
            raise _RowError("An exchange rate was given without a currency; "
                            "map a Currency column or remove the rate.")
        cash = default_cash
        rate = None
    else:
        ccy = row.currency
        if ccy in by_currency:
            cash = by_currency[ccy]
        elif default_cash in gl.accounts and gl.accounts[default_cash].currency == ccy:
            cash = default_cash
        else:
            raise _RowError(
                f"This row is in {ccy}, but no {ccy} cash account is set up for this import. "
                f"Create a {ccy} account and select it, or remove the currency from the row."
            )
        rate = row.fx_rate

    if cash not in gl.accounts:
        raise _RowError(f"Cash account '{cash}' does not exist.")
    acct_ccy = gl.accounts[cash].currency
    if row.currency is not None and acct_ccy != row.currency:
        raise _RowError(f"The row is in {row.currency} but cash account '{cash}' is in {acct_ccy}.")
    if acct_ccy == gl.base_currency:
        rate = None     # nothing to convert; a base-currency row's rate is irrelevant
    return cash, rate


def _check_currency_fields(row: ParsedTransactionRow) -> None:
    """For rows with no cash account: a rate without a currency can't be applied."""
    if row.fx_rate is not None and row.currency is None:
        raise _RowError("An exchange rate was given without a currency; "
                        "map a Currency column or remove the rate.")


# ---------------------------------------------------------------------------
# Investments
# ---------------------------------------------------------------------------

def make_investment_poster(
    engine,
    cash_account: str,
    *,
    cash_accounts_by_currency: Optional[Dict[str, str]] = None,
    default_report_line: Optional[str] = None,
    holding_account_name: Callable[[str], str] = lambda symbol: f"{symbol} Holding",
) -> PosterFn:
    """
    engine: an InvestmentEngine.
    cash_account: the default cash account chosen for the import.
    cash_accounts_by_currency: optional {"USD": "USD Brokerage", ...} for files
        that mix currencies.
    default_report_line: if given, a symbol with no holding yet gets one
        created (backing asset account named by holding_account_name). If None,
        rows for unknown symbols are refused.
    """
    by_ccy = _normalize_map(cash_accounts_by_currency)

    def _ensure_holding(symbol: str) -> None:
        if engine.get_holding(symbol) is not None:
            return
        if default_report_line is None:
            raise _RowError(f"No holding for {symbol}. Create it first, or choose a default report line.")
        ok, msg = engine.add_holding(symbol, holding_account_name(symbol), default_report_line)
        if not ok:
            raise _RowError(f"Couldn't create holding {symbol}: {msg}")

    def poster(row: ParsedTransactionRow) -> Tuple[bool, str]:
        try:
            symbol = row.symbol.strip().upper()
            action = row.action

            if action == "buy":
                qty = _need(row.quantity, "quantity", row)
                price = _need(row.price, "price", row, positive=False)
                cash, rate = _resolve_cash(engine, row, cash_account, by_ccy)
                _ensure_holding(symbol)
                return engine.buy(symbol, row.date, qty, price, cash, fees=row.fee, fx_rate=rate)

            if action == "sell":
                qty = _need(row.quantity, "quantity", row)
                price = _need(row.price, "price", row, positive=False)
                cash, rate = _resolve_cash(engine, row, cash_account, by_ccy)
                _ensure_holding(symbol)
                return engine.sell(symbol, row.date, qty, price, cash, fees=row.fee, fx_rate=rate)

            if action == "dividend":
                amount = row.amount
                if amount is None and row.quantity is not None and row.price is not None:
                    amount = row.quantity * row.price
                amount = _need(amount, "amount", row)
                cash, rate = _resolve_cash(engine, row, cash_account, by_ccy)
                _ensure_holding(symbol)
                return engine.record_dividend(symbol, row.date, amount, cash, fx_rate=rate)

            if action == "drip":
                amount = _need(row.amount, "amount", row)
                qty = _need(row.quantity, "quantity", row)
                _check_currency_fields(row)
                _ensure_holding(symbol)
                return engine.record_dividend_reinvestment(
                    symbol, row.date, amount, qty, currency=row.currency, fx_rate=row.fx_rate)

            if action == "split":
                new = _need(row.split_new, "split ratio", row)
                old = _need(row.split_old, "split ratio", row)
                _ensure_holding(symbol)
                return engine.record_stock_split(symbol, row.date, new, old)

            return False, f"'{action}' rows aren't supported for investments."
        except _RowError as e:
            return False, str(e)

    return poster


# ---------------------------------------------------------------------------
# Crypto
# ---------------------------------------------------------------------------

def make_crypto_poster(
    engine,
    cash_account: str,
    wallet_name: str,
    *,
    cash_accounts_by_currency: Optional[Dict[str, str]] = None,
    counter_wallet: Optional[str] = None,
    default_report_line: Optional[str] = None,
    holding_account_name: Callable[[str, str], str] = lambda asset, wallet: f"{asset} ({wallet})",
) -> PosterFn:
    """
    engine: a CryptoEngine.
    cash_account: the default fiat account for buys and sells.
    wallet_name: the wallet this file belongs to.
    counter_wallet: the other wallet for transfer_in / transfer_out rows
        (transfer_out: wallet_name -> counter_wallet; transfer_in: the reverse).
        Without it, transfer rows are refused. A transfer row's fee is
        read as a network fee in UNITS of the asset, paid in kind.
    default_report_line / holding_account_name: as for investments; a missing
        holding is created in the relevant wallet when a default is given.
    """
    by_ccy = _normalize_map(cash_accounts_by_currency)

    def _ensure_holding(asset: str, wallet: str) -> None:
        if engine.get_holding(asset, wallet) is not None:
            return
        if engine.get_wallet(wallet) is None:
            raise _RowError(f"Wallet '{wallet}' does not exist.")
        if default_report_line is None:
            raise _RowError(f"No {asset} holding in wallet '{wallet}'. Create it first, "
                            "or choose a default report line.")
        ok, msg = engine.add_holding(asset, wallet, holding_account_name(asset, wallet), default_report_line)
        if not ok:
            raise _RowError(f"Couldn't create {asset} holding in '{wallet}': {msg}")

    def poster(row: ParsedTransactionRow) -> Tuple[bool, str]:
        try:
            asset = row.symbol.strip().upper()
            action = row.action

            if action in ("buy", "sell"):
                qty = _need(row.quantity, "quantity", row)
                price = _need(row.price, "price", row, positive=False)
                cash, rate = _resolve_cash(engine, row, cash_account, by_ccy)
                _ensure_holding(asset, wallet_name)
                method = engine.buy if action == "buy" else engine.sell
                return method(asset, wallet_name, row.date, qty, price, cash, fees=row.fee, fx_rate=rate)

            if action in ("staking", "reward", "airdrop"):
                qty = _need(row.quantity, "quantity", row)
                fmv = row.price
                if fmv is None and row.amount is not None:
                    fmv = row.amount / qty
                fmv = _need(fmv, "price (fair market value per unit)", row)
                _check_currency_fields(row)
                _ensure_holding(asset, wallet_name)
                return engine.record_staking_reward(
                    asset, wallet_name, row.date, qty, fmv, kind=action,
                    currency=row.currency, fx_rate=row.fx_rate)

            if action in ("transfer_in", "transfer_out"):
                qty = _need(row.quantity, "quantity", row)
                if counter_wallet is None:
                    raise _RowError("Transfers need a counterpart wallet; none was chosen for this import.")
                src, dst = ((wallet_name, counter_wallet) if action == "transfer_out"
                            else (counter_wallet, wallet_name))
                _ensure_holding(asset, dst)
                return engine.transfer(asset, row.date, qty, src, dst, network_fee=row.fee)

            return False, f"'{action}' rows aren't supported for crypto."
        except _RowError as e:
            return False, str(e)

    return poster
