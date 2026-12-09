# investment_engine.py
# For CogniFinance -- Investments module (traditional securities)
#
# Fully separate from crypto_engine.py by deliberate architectural
# decision (see the Investment & Crypto planning brief): crypto's
# messier feature surface -- wallets vs. exchange accounts, on-chain
# transfers, staking/airdrop income -- never touches this file, and
# this file's simpler buy/sell/dividend model never gets bent out of
# shape to accommodate crypto. The only thing shared between the two
# engines is lot_matcher.py (pure FIFO/specific-lot math) and the fact
# that both post through gl.record_transaction() like everything else.
#
# v1 scope (deliberately minimal -- see open questions in the planning
# brief, resolved here for v1 so building could start):
#   - Buy, sell, cash dividends. That's it.
#   - Corporate actions (splits, spin-offs, mergers, DRIP) are NOT
#     handled in v1. Calling attention to that explicitly rather than
#     silently mishandling one if it comes up -- see NotImplementedError
#     in record_stock_split() below, which exists as a landing spot for
#     that decision rather than leaving it undiscoverable.
#
# A holding is a POSITION: one symbol held in one brokerage account
# (e.g. AAPL in a taxable account and AAPL in a TFSA are two positions
# with separate lots, separate cost basis and separate realized gains).
# Each brokerage account is flagged 'taxable' or 'sheltered'; sheltered
# positions are tracked fully but can be excluded from tax reporting
# (get_realized_gains(taxable_only=True)). Dollars still post to the same
# ledger accounts either way -- the flag is applied at the report layer.
#
# This module has zero jurisdiction knowledge. It tracks lots, applies
# whichever cost-basis method the user selected for a given holding,
# and computes realized gains/losses correctly. Which categorization a
# jurisdiction's tax filing wants is the template layer's job
# (tax_manager.py / tax_calculator.py), not this file's. See the
# planning brief for why FIFO is not a safe universal default (UK/
# Canada/France all require something else).

import csv
import json
import logging
from dataclasses import dataclass
from datetime import date as _date, datetime as _datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, List, Tuple, Optional

from lot_matcher import (
    Lot, consume_fifo, consume_specific_lots, consume_average, pool_lots, LotMatcherError,
)
from currency import to_base, parse_decimal, normalize_currency
from schema_migrations import Migration, run_migrations, get_version, set_version
import superficial_loss as sl_rules

logger = logging.getLogger(__name__)

ZERO = Decimal("0.00")

# Report-line / account-name constants this engine posts to. The Asset
# report line for a given holding is chosen by the caller from
# ledger.VALID_REPORT_LINES_BY_TYPE["Asset"] at add_holding() time (e.g.
# "Investment — Equities", "Investment — Bonds", "Investment — Mutual
# Funds") -- those entries must exist in ledger.py's
# REPORT_LINE_METADATA before this engine is used; see the accompanying
# patch. The realized-gains/losses/dividend accounts below are fixed
# account names (Revenue/Expense) this engine manages on its own.
REALIZED_GAINS_ACCOUNT = "Realized Gains — Investments"
REALIZED_GAINS_REPORT_LINE = "Investment — Realized Gains"
REALIZED_LOSSES_ACCOUNT = "Realized Losses — Investments"
REALIZED_LOSSES_REPORT_LINE = "Investment — Realized Losses"
DIVIDEND_INCOME_ACCOUNT = "Dividend Income — Investments"
DIVIDEND_INCOME_REPORT_LINE = "Investment — Dividend Income"

# Withholding tax taken at source on a distribution. It is income tax the
# investor paid, so it uses the ledger's existing "Income Tax Expense" line.
WITHHOLDING_TAX_ACCOUNT = "Withholding Tax — Investments"
WITHHOLDING_TAX_REPORT_LINE = "Income Tax Expense"

RETURN_OF_CAPITAL = "return_of_capital"

# Distribution type -> (label, ledger income account, report line). These
# are LABELS for what the payer reported, nothing more: the engine does no
# gross-up, credit or classification of its own (that belongs to the tax
# template layer). 'dividend' is the original generic type. The report
# lines below must exist in ledger.py's REPORT_LINE_METADATA (Revenue,
# subcategory "Investment Income"); accounts are created on first use.
DISTRIBUTION_TYPES = {
    "dividend": ("Dividend", DIVIDEND_INCOME_ACCOUNT, DIVIDEND_INCOME_REPORT_LINE),
    "dividend_eligible": ("Eligible dividend", "Eligible Dividend Income — Investments",
                          "Investment — Eligible Dividends"),
    "dividend_non_eligible": ("Non-eligible dividend", "Non-Eligible Dividend Income — Investments",
                              "Investment — Non-Eligible Dividends"),
    "interest": ("Interest", "Interest Income — Investments", "Investment — Interest Income"),
    "capital_gain_distribution": ("Capital gain distribution", "Capital Gain Distributions — Investments",
                                  "Investment — Capital Gain Distributions"),
    "foreign_income": ("Foreign income", "Foreign Income — Investments", "Investment — Foreign Income"),
}
DISTRIBUTION_LABELS = {**{k: v[0] for k, v in DISTRIBUTION_TYPES.items()}, RETURN_OF_CAPITAL: "Return of capital"}

DISTRIBUTION_BACKFILL_KEY = "investment_distribution_backfill"

VALID_COST_BASIS_METHODS = ("FIFO", "SPECIFIC", "ACB")
VALID_TAX_STATUSES = ("taxable", "sheltered")

# Created by migration v2 for every install; existing holdings are moved
# into it. It is the account used when a caller doesn't name one.
DEFAULT_INVESTMENT_ACCOUNT = "Default"
SCHEMA_MODULE = "investment"

NO_LEDGER_TX = 0

class InvestmentEngineError(ValueError):
    pass


class AmbiguousHoldingError(InvestmentEngineError):
    """A symbol is held in more than one brokerage account and the caller
    didn't say which."""
    def __init__(self, symbol: str, accounts: List[str]):
        self.symbol = symbol
        self.accounts = accounts
        super().__init__(
            f"'{symbol}' is held in more than one account ({', '.join(accounts)}); choose which one."
        )


@dataclass
class Holding:
    """One position: a symbol in a brokerage account. `account_name` is
    the backing LEDGER asset account; `investment_account` is the
    brokerage account the position lives in."""
    id: int
    symbol: str
    account_name: str
    cost_basis_method: str
    investment_account: str = DEFAULT_INVESTMENT_ACCOUNT
    tax_status: str = "taxable"
    price_currency: Optional[str] = None   # None = quoted in the base currency


@dataclass
class InvestmentAccount:
    id: int
    name: str
    tax_status: str


_HOLDING_SELECT = (
    "SELECT h.id, h.symbol, h.account_name, h.cost_basis_method, a.name, a.tax_status, h.price_currency "
    "FROM sql_investment_holdings h "
    "JOIN sql_investment_accounts a ON h.investment_account_id = a.id"
)


# ---------------------------------------------------------------------
# Schema migrations (see schema_migrations.py). v1 is the baseline
# created by InvestmentEngine._create_baseline_schema().
# ---------------------------------------------------------------------

def _migrate_v2_multi_account_positions(conn, cur):
    """Holdings become positions (symbol + brokerage account).

    Rebuilds sql_investment_holdings without UNIQUE(symbol) -- SQLite
    can't drop a constraint in place -- using the documented
    create-copy-drop-rename sequence. Row ids are preserved, so every
    child table (lots, realized, undo log, corporate actions) that
    references holding ids stays valid. All existing holdings land in a
    'Default' taxable brokerage account.
    """
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sql_investment_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            tax_status TEXT NOT NULL DEFAULT 'taxable'
                CHECK (tax_status IN ('taxable', 'sheltered'))
        )
    """)
    cur.execute(
        "INSERT OR IGNORE INTO sql_investment_accounts (name, tax_status) VALUES (?, 'taxable')",
        (DEFAULT_INVESTMENT_ACCOUNT,),
    )
    cur.execute("SELECT id FROM sql_investment_accounts ORDER BY id LIMIT 1")
    default_id = cur.fetchone()[0]

    cur.execute("""
        CREATE TABLE sql_investment_holdings_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT NOT NULL,
            account_name TEXT NOT NULL UNIQUE,
            cost_basis_method TEXT DEFAULT 'FIFO',
            investment_account_id INTEGER NOT NULL,
            UNIQUE (symbol, investment_account_id),
            FOREIGN KEY(investment_account_id) REFERENCES sql_investment_accounts(id)
        )
    """)
    cur.execute(
        "INSERT INTO sql_investment_holdings_new "
        "(id, symbol, account_name, cost_basis_method, investment_account_id) "
        "SELECT id, symbol, account_name, cost_basis_method, ? FROM sql_investment_holdings",
        (default_id,),
    )
    cur.execute("DROP TABLE sql_investment_holdings")
    cur.execute("ALTER TABLE sql_investment_holdings_new RENAME TO sql_investment_holdings")


def _migrate_v3_realized_lot_detail(conn, cur):
    """Per-lot breakdown of each realized sale (which lots were consumed,
    when they were acquired, and each lot's share of cost/proceeds/gain).

    Purely additive. Sales recorded before this migration have no child
    rows and are reported as "lot detail unavailable" -- the lots they
    consumed were overwritten at the time, so it can't be reconstructed
    honestly, and guessing would put made-up acquisition dates into tax
    reports."""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sql_investment_realized_lots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            realized_id INTEGER NOT NULL,
            date_acquired TEXT NOT NULL,
            quantity TEXT NOT NULL,
            cost_basis TEXT NOT NULL,
            proceeds TEXT NOT NULL,
            realized_gain TEXT NOT NULL,
            acquiring_tx_id INTEGER,
            FOREIGN KEY(realized_id) REFERENCES sql_investment_realized(id)
        )
    """)
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_investment_realized_lots_realized "
        "ON sql_investment_realized_lots(realized_id)"
    )


def _add_column_if_missing(cur, table: str, column: str, definition: str):
    """ALTER TABLE ... ADD COLUMN, skipped when the column is already there
    (SQLite has no IF NOT EXISTS for columns), so a migration is safe to
    re-run against a database that already has part of its changes."""
    cur.execute(f"PRAGMA table_info({table})")
    if column not in [row[1] for row in cur.fetchall()]:
        cur.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _migrate_v4_average_cost(conn, cur):
    """Support for the ACB (average cost) method.

    * realized_lots.pooled marks lot rows that came from an average-cost
      pool. Their date_acquired is only "when the pool last changed", not
      an acquisition date, so reports must not present it as one.
    * sql_investment_method_changes is an audit trail of cost-basis-method
      switches. Switching to ACB merges open lots (lossy and not
      reversible via Undo), which is exactly what someone may later need
      to be able to explain."""
    _add_column_if_missing(cur, "sql_investment_realized_lots", "pooled", "INTEGER NOT NULL DEFAULT 0")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sql_investment_method_changes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            holding_id INTEGER NOT NULL,
            changed_at TEXT NOT NULL,
            from_method TEXT NOT NULL,
            to_method TEXT NOT NULL,
            lots_pooled INTEGER NOT NULL DEFAULT 0,
            quantity TEXT NOT NULL,
            total_cost_basis TEXT NOT NULL,
            FOREIGN KEY(holding_id) REFERENCES sql_investment_holdings(id)
        )
    """)


def _migrate_v5_distributions(conn, cur):
    """Structured distribution records + deemed gains.

    * sql_investment_distributions: one row per distribution / return of
      capital (type, gross, withholding, net, and for ROC the basis
      reduction and any excess recognised as gain). The ledger alone only
      holds a description string per transaction, which is not enough to
      report income by symbol and type or to total foreign withholding.
    * sql_investment_realized.kind: 'sale' for ordinary sales,
      'roc_excess' for the deemed gain when a return of capital exceeds
      cost basis. Existing rows are all sales."""
    _add_column_if_missing(cur, "sql_investment_realized", "kind", "TEXT NOT NULL DEFAULT 'sale'")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sql_investment_distributions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            holding_id INTEGER NOT NULL,
            tx_id INTEGER NOT NULL,
            date TEXT NOT NULL,
            dist_type TEXT NOT NULL,
            gross_amount TEXT NOT NULL,
            withholding_tax TEXT NOT NULL DEFAULT '0.00',
            net_amount TEXT NOT NULL,
            basis_reduction TEXT NOT NULL DEFAULT '0.00',
            excess_gain TEXT NOT NULL DEFAULT '0.00',
            reinvested INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(holding_id) REFERENCES sql_investment_holdings(id)
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_investment_distributions_tx "
                "ON sql_investment_distributions(tx_id)")


def _migrate_v6_price_currency(conn, cur):
    """Which currency a position's market price is quoted in.

    NULL means the base currency, which is every existing position. Cost
    basis is always kept in base currency, so valuing a foreign-quoted
    holding (say a US stock for a Canadian user) needs to know the quote
    currency to convert its price before comparing it with cost."""
    _add_column_if_missing(cur, "sql_investment_holdings", "price_currency", "TEXT")


def _migrate_v7_superficial_loss(conn, cur):
    """Support for Canada's superficial loss rule.

    * sql_investment_acquisitions: every time units were acquired (buys,
      reinvested distributions, and units an AFFILIATED person -- a spouse,
      a corporation you control -- bought, which the rule also counts).
      Lots only keep what is still unsold, so without this log "what was
      bought in the 61 days around a sale" can't be answered after the fact.
      Existing history is rebuilt from the open lots plus the lot detail of
      past sales (kind 'reconstructed'); sales older than lot detail, and
      the per-purchase dates inside an average-cost pool, can't be
      recovered, which the analysis reports instead of guessing.
    * sql_investment_superficial_applied: denied losses that were added to
      the cost base of replacement units (one row per target position)."""
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sql_investment_acquisitions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            holding_id INTEGER,
            tx_id INTEGER,
            date TEXT NOT NULL,
            quantity TEXT NOT NULL,
            kind TEXT NOT NULL,
            note TEXT,
            FOREIGN KEY(holding_id) REFERENCES sql_investment_holdings(id)
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_investment_acquisitions_tx ON sql_investment_acquisitions(tx_id)")
    cur.execute("""
        CREATE TABLE IF NOT EXISTS sql_investment_superficial_applied (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            realized_id INTEGER NOT NULL,
            target_holding_id INTEGER NOT NULL,
            tx_id INTEGER NOT NULL,
            amount TEXT NOT NULL,
            applied_on TEXT NOT NULL,
            FOREIGN KEY(realized_id) REFERENCES sql_investment_realized(id),
            FOREIGN KEY(target_holding_id) REFERENCES sql_investment_holdings(id)
        )
    """)
    cur.execute("CREATE INDEX IF NOT EXISTS idx_investment_superficial_applied_realized "
                "ON sql_investment_superficial_applied(realized_id)")
    cur.execute("SELECT COUNT(*) FROM sql_investment_acquisitions")
    if cur.fetchone()[0] == 0:
        cur.execute(
            "INSERT INTO sql_investment_acquisitions (holding_id, tx_id, date, quantity, kind) "
            "SELECT holding_id, acquiring_tx_id, date_acquired, quantity, 'reconstructed' FROM sql_investment_lots"
        )
        cur.execute(
            "INSERT INTO sql_investment_acquisitions (holding_id, tx_id, date, quantity, kind) "
            "SELECT r.holding_id, l.acquiring_tx_id, l.date_acquired, l.quantity, 'reconstructed' "
            "FROM sql_investment_realized_lots l JOIN sql_investment_realized r ON l.realized_id = r.id"
        )


INVESTMENT_MIGRATIONS = [
    Migration(2, "multi-account positions", _migrate_v2_multi_account_positions),
    Migration(3, "realized-sale lot detail", _migrate_v3_realized_lot_detail),
    Migration(4, "average cost (ACB) support", _migrate_v4_average_cost),
    Migration(5, "distribution records and deemed gains", _migrate_v5_distributions),
    Migration(6, "position price currency", _migrate_v6_price_currency),
    Migration(7, "superficial loss support", _migrate_v7_superficial_loss),
]


class InvestmentEngine:
    """Wraps a GeneralLedger connection with per-security lot tracking.

    Every dollar movement still posts through gl.record_transaction()
    -- this class never writes a dr/cr amount anywhere else, so the
    ledger's own balancing/validation/period-lock logic still applies
    to every investment transaction. Quantities and per-unit cost basis
    (concepts the plain ledger has no notion of) live in this module's
    own tables, in the same encrypted database file, following the
    same "own tables, own connection" pattern as the rest of the app.
    """

    def __init__(self, gl):
        self.gl = gl
        self._init_db()
        self._ensure_shared_accounts_exist()

    # ---------------------------------------------------------------
    # Schema
    # ---------------------------------------------------------------

    def _init_db(self):
        self._create_baseline_schema()

        def has_user_data(cur) -> bool:
            cur.execute("SELECT COUNT(*) FROM sql_investment_holdings")
            return cur.fetchone()[0] > 0

        # Raises schema_migrations.MigrationError (database left at the last
        # good version, backup path in the message) if an upgrade fails.
        run_migrations(self.gl, SCHEMA_MODULE, INVESTMENT_MIGRATIONS, has_user_data)
        try:
            self._backfill_legacy_distributions()
        except Exception as e:  # never block start-up; it simply retries next launch
            logger.warning(f"InvestmentEngine: distribution backfill skipped ({e})")

    def _create_baseline_schema(self):
        """Schema v1: every table as it existed before the migration
        runner. Idempotent; later structural changes live in
        INVESTMENT_MIGRATIONS, never here."""
        conn, cur = self.gl._connect()
        try:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sql_investment_holdings (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT UNIQUE,
                    account_name TEXT UNIQUE,
                    cost_basis_method TEXT DEFAULT 'FIFO'
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sql_investment_lots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    holding_id INTEGER NOT NULL,
                    date_acquired TEXT NOT NULL,
                    quantity TEXT NOT NULL,
                    cost_basis_per_unit TEXT NOT NULL,
                    acquiring_tx_id INTEGER,
                    FOREIGN KEY(holding_id) REFERENCES sql_investment_holdings(id)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sql_investment_realized (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    holding_id INTEGER NOT NULL,
                    date TEXT NOT NULL,
                    quantity TEXT NOT NULL,
                    cost_basis TEXT NOT NULL,
                    proceeds TEXT NOT NULL,
                    realized_gain TEXT NOT NULL,
                    disposing_tx_id INTEGER,
                    FOREIGN KEY(holding_id) REFERENCES sql_investment_holdings(id)
                )
            """)
            # Append-only undo log: one row per buy/sell/dividend,
            # written BEFORE the lot table is mutated, so a later
            # void_last_transaction() can restore exactly what was
            # there before. Never edited after insert, only ever
            # marked undone=1 (same "append-only" ethos as the
            # ledger's own void_transaction/edit_transaction) --
            # that's what lets a second undo correctly see past an
            # already-undone entry to the one before it.
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sql_investment_tx_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    holding_id INTEGER NOT NULL,
                    tx_id INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    lots_before TEXT NOT NULL,
                    undone INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(holding_id) REFERENCES sql_investment_holdings(id)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS sql_investment_corporate_actions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    holding_id INTEGER NOT NULL,
                    date TEXT NOT NULL,
                    action TEXT NOT NULL,
                    numerator TEXT NOT NULL,
                    denominator TEXT NOT NULL,
                    log_id INTEGER,
                    undone INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(holding_id) REFERENCES sql_investment_holdings(id)
                )
            """)
            conn.commit()
        finally:
            conn.close()

    def _ensure_shared_accounts_exist(self):
        """Create the fixed Revenue/Expense accounts this engine needs,
        idempotently. Per-holding Asset accounts are created explicitly
        via add_holding() instead, since those need a caller-chosen
        symbol and report line."""
        for name, acc_type, report_line in (
            (REALIZED_GAINS_ACCOUNT, "Revenue", REALIZED_GAINS_REPORT_LINE),
            (REALIZED_LOSSES_ACCOUNT, "Expense", REALIZED_LOSSES_REPORT_LINE),
            (DIVIDEND_INCOME_ACCOUNT, "Revenue", DIVIDEND_INCOME_REPORT_LINE),
        ):
            if name not in self.gl.accounts:
                ok, msg = self.gl.create_account(name, acc_type, report_line)
                if not ok:
                    logger.warning(f"InvestmentEngine could not create '{name}': {msg}")

    # ---------------------------------------------------------------
    # Multi-currency
    #
    # Rules (same in both engines):
    #   * Lots, cost basis, proceeds and realized gains are ALWAYS held
    #     in the ledger's BASE currency. lot_matcher never sees anything else.
    #   * Price and fees passed to buy()/sell(), and the amount passed to
    #     record_dividend(), are in the CASH ACCOUNT's own currency (what
    #     actually left or arrived). If that account is foreign, the amount
    #     is converted to base at the rate for the transaction date (or an
    #     explicit fx_rate=), and the cash leg posts through the ledger's
    #     FxInfo so the native amount and rate are stored on the line.
    #   * Holding accounts stay in the base currency, carried at cost.
    # ---------------------------------------------------------------

    def _cash_leg(self, cash_account, native_amount, date, fx_rate=None, fx_rate_source=None):
        """(base_amount, fx) for the cash side of a trade. fx is None --
        and the amount is returned untouched -- for a base-currency or
        unknown account (the ledger reports a missing account itself).
        Raises ValueError (e.g. no rate on file) for the caller to return."""
        acc = self.gl.accounts.get(cash_account)
        if acc is None or acc.currency == self.gl.base_currency:
            return native_amount, None
        return self.gl.convert_to_base(cash_account, native_amount, date, fx_rate, fx_rate_source)

    def _amount_to_base(self, amount, currency, date, fx_rate=None):
        """Convert an amount that has no cash account to carry its currency
        (a reinvested dividend, a reward's fair market value). Returns
        (base_amount, note); note is text for the ledger description so the
        native amount and rate stay visible. currency=None means base."""
        if not currency:
            return amount, ""
        code = normalize_currency(currency)
        if code == self.gl.base_currency:
            return amount, ""
        if fx_rate is not None:
            rate = parse_decimal(fx_rate, "rate")
            if rate <= ZERO:
                raise ValueError("Rate must be greater than zero.")
        else:
            found = self.gl.get_fx_rate(code, self.gl.base_currency, date)
            if found is None:
                raise ValueError(
                    f"No {code}->{self.gl.base_currency} rate on or before {date}. "
                    "Add one with set_fx_rate() or pass fx_rate=."
                )
            rate = found.rate
        return to_base(amount, rate), f" [{amount} {code} @ {rate}]"

    # ---------------------------------------------------------------
    # Holdings
    # ---------------------------------------------------------------

    # ---------------------------------------------------------------
    # Brokerage accounts (where a position is held; taxable vs sheltered)
    # ---------------------------------------------------------------

    @staticmethod
    def default_ledger_account_name(symbol: str, investment_account: Optional[str] = None) -> str:
        """Conventional name for the ledger asset account backing a new
        position. Unchanged ('Investment: AAPL') for the default account
        so existing naming and CSV auto-creation behave as before; other
        accounts get a suffix so the same symbol can't collide."""
        symbol = symbol.strip().upper()
        if not investment_account or investment_account == DEFAULT_INVESTMENT_ACCOUNT:
            return f"Investment: {symbol}"
        return f"Investment: {symbol} ({investment_account})"

    def add_investment_account(self, name: str, tax_status: str = "taxable") -> Tuple[bool, str]:
        name = (name or "").strip()
        if not name:
            return False, "Account name is required."
        if tax_status not in VALID_TAX_STATUSES:
            return False, f"Invalid tax status '{tax_status}'."
        conn, cur = self.gl._connect()
        try:
            # Case-insensitive on purpose: 'tfsa' and 'TFSA' are the same account.
            cur.execute("SELECT 1 FROM sql_investment_accounts WHERE name = ? COLLATE NOCASE", (name,))
            if cur.fetchone():
                return False, f"Brokerage account '{name}' already exists."
            cur.execute("INSERT INTO sql_investment_accounts (name, tax_status) VALUES (?, ?)", (name, tax_status))
            conn.commit()
            return True, f"Brokerage account '{name}' added ({tax_status})."
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            conn.close()

    def list_investment_accounts(self) -> List[InvestmentAccount]:
        conn, cur = self.gl._connect()
        try:
            cur.execute("SELECT id, name, tax_status FROM sql_investment_accounts ORDER BY id")
            return [InvestmentAccount(*row) for row in cur.fetchall()]
        finally:
            conn.close()

    def get_investment_account(self, name: str) -> Optional[InvestmentAccount]:
        conn, cur = self.gl._connect()
        try:
            cur.execute(
                "SELECT id, name, tax_status FROM sql_investment_accounts WHERE name = ? COLLATE NOCASE",
                ((name or "").strip(),),
            )
            row = cur.fetchone()
            return InvestmentAccount(*row) if row else None
        finally:
            conn.close()

    def set_investment_account_tax_status(self, name: str, tax_status: str) -> Tuple[bool, str]:
        """Changes how the account's positions are REPORTED (taxable vs
        sheltered). Lots, cost basis and ledger postings are untouched."""
        if tax_status not in VALID_TAX_STATUSES:
            return False, f"Invalid tax status '{tax_status}'."
        account = self.get_investment_account(name)
        if account is None:
            return False, f"Unknown brokerage account '{name}'."
        conn, cur = self.gl._connect()
        try:
            cur.execute("UPDATE sql_investment_accounts SET tax_status = ? WHERE id = ?", (tax_status, account.id))
            conn.commit()
            return True, f"'{account.name}' is now {tax_status}."
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            conn.close()

    def rename_investment_account(self, old_name: str, new_name: str) -> Tuple[bool, str]:
        """Label only: positions reference the account by id, and the
        ledger accounts backing them keep their existing names."""
        new_name = (new_name or "").strip()
        if not new_name:
            return False, "New account name is required."
        account = self.get_investment_account(old_name)
        if account is None:
            return False, f"Unknown brokerage account '{old_name}'."
        clash = self.get_investment_account(new_name)
        if clash is not None and clash.id != account.id:
            return False, f"Brokerage account '{clash.name}' already exists."
        conn, cur = self.gl._connect()
        try:
            cur.execute("UPDATE sql_investment_accounts SET name = ? WHERE id = ?", (new_name, account.id))
            conn.commit()
            return True, f"Renamed '{account.name}' to '{new_name}'."
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            conn.close()

    # ---------------------------------------------------------------
    # Holdings (positions)
    # ---------------------------------------------------------------

    def add_holding(self, symbol: str, account_name: str, report_line: str,
                     cost_basis_method: str = "FIFO",
                     investment_account: Optional[str] = None,
                     price_currency: Optional[str] = None) -> Tuple[bool, str]:
        """Register a new position (a symbol in a brokerage account).
        Creates the backing Asset ledger account (via the ledger, so it
        obeys the ledger's own report_line validation) and this engine's
        holding row together. `account_name` is the LEDGER account;
        `investment_account` is the brokerage account (None = the
        default one). The same symbol may be added once per brokerage
        account.
        """
        symbol = symbol.strip().upper()
        if not symbol:
            return False, "Symbol is required."
        if cost_basis_method not in VALID_COST_BASIS_METHODS:
            return False, f"Invalid cost basis method '{cost_basis_method}'."
        try:
            price_currency = self._normalize_price_currency(price_currency)
        except ValueError as e:
            return False, str(e)

        if investment_account:
            brokerage = self.get_investment_account(investment_account)
            if brokerage is None:
                return False, f"Unknown brokerage account '{investment_account}'. Add it first."
        else:
            accounts = self.list_investment_accounts()
            if not accounts:
                return False, "No brokerage accounts exist yet."
            brokerage = accounts[0]  # the original default, even if it was renamed

        conn, cur = self.gl._connect()
        try:
            cur.execute(
                "SELECT 1 FROM sql_investment_holdings WHERE symbol = ? AND investment_account_id = ?",
                (symbol, brokerage.id),
            )
            if cur.fetchone():
                return False, f"Holding '{symbol}' already exists in '{brokerage.name}'."
        finally:
            conn.close()

        ok, msg = self.gl.create_account(account_name, "Asset", report_line)
        if not ok:
            return False, f"Could not create holding account: {msg}"

        conn, cur = self.gl._connect()
        try:
            cur.execute(
                "INSERT INTO sql_investment_holdings "
                "(symbol, account_name, cost_basis_method, investment_account_id, price_currency) "
                "VALUES (?, ?, ?, ?, ?)",
                (symbol, account_name, cost_basis_method, brokerage.id, price_currency),
            )
            conn.commit()
            return True, f"Holding '{symbol}' added to '{brokerage.name}'."
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            conn.close()

    def get_holding(self, symbol: str, investment_account: Optional[str] = None) -> Optional[Holding]:
        """The position for `symbol`. With `investment_account` given,
        exactly that position (or None). Without it: the one position if
        the symbol is held in a single account, None if not held at all,
        and AmbiguousHoldingError if it's held in several."""
        symbol = symbol.strip().upper()
        query = _HOLDING_SELECT + " WHERE h.symbol = ?"
        params = [symbol]
        if investment_account:
            query += " AND a.name = ? COLLATE NOCASE"
            params.append(investment_account.strip())
        query += " ORDER BY a.id"
        conn, cur = self.gl._connect()
        try:
            cur.execute(query, params)
            rows = cur.fetchall()
        finally:
            conn.close()
        if not rows:
            return None
        if len(rows) > 1:
            raise AmbiguousHoldingError(symbol, [r[4] for r in rows])
        return Holding(*rows[0])

    def get_holding_by_id(self, holding_id: int) -> Optional[Holding]:
        conn, cur = self.gl._connect()
        try:
            cur.execute(_HOLDING_SELECT + " WHERE h.id = ?", (holding_id,))
            row = cur.fetchone()
            return Holding(*row) if row else None
        finally:
            conn.close()

    def _holding_or_error(self, symbol: str, investment_account: Optional[str] = None) -> Tuple[Optional[Holding], str]:
        """(holding, "") or (None, user-facing message) -- for the
        (ok, msg)-returning action methods."""
        try:
            holding = self.get_holding(symbol, investment_account)
        except AmbiguousHoldingError as e:
            return None, str(e)
        if holding is None:
            where = f" in '{investment_account}'" if investment_account else ""
            return None, f"Unknown holding '{symbol}'{where}."
        return holding, ""

    @staticmethod
    def _label(holding: Holding) -> str:
        """Symbol, plus the brokerage account for anything outside the
        default one -- used in ledger descriptions so same-symbol
        transactions in different accounts stay distinguishable."""
        if holding.investment_account == DEFAULT_INVESTMENT_ACCOUNT:
            return holding.symbol
        return f"{holding.symbol} [{holding.investment_account}]"

    def list_holdings(self) -> List[Holding]:
        conn, cur = self.gl._connect()
        try:
            cur.execute(_HOLDING_SELECT + " ORDER BY h.symbol, a.id")
            return [Holding(*row) for row in cur.fetchall()]
        finally:
            conn.close()

    def _open_lots(self, cur, holding_id: int) -> List[Lot]:
        cur.execute(
            "SELECT id, date_acquired, quantity, cost_basis_per_unit FROM sql_investment_lots WHERE holding_id = ?",
            (holding_id,),
        )
        return [
            Lot(id=str(r[0]), date_acquired=r[1], quantity=Decimal(r[2]), cost_basis_per_unit=Decimal(r[3]))
            for r in cur.fetchall()
        ]

    def _insert_acquired_lot(self, cur, holding: Holding, date: str, quantity: Decimal,
                             cost_basis_per_unit: Decimal, acquiring_tx_id: Optional[int]):
        """Add newly acquired units (a buy or a reinvested dividend).

        FIFO / SPECIFIC positions get a new lot, as always. An ACB
        position instead folds the new units into its single pooled lot
        at the new weighted-average cost; the pool has no one acquiring
        transaction, so that column is left empty. Callers log their undo
        snapshot BEFORE calling this, so undo restores the pre-merge state."""
        if holding.cost_basis_method != "ACB":
            cur.execute(
                "INSERT INTO sql_investment_lots (holding_id, date_acquired, quantity, cost_basis_per_unit, acquiring_tx_id) "
                "VALUES (?, ?, ?, ?, ?)",
                (holding.id, date, str(quantity), str(cost_basis_per_unit), acquiring_tx_id),
            )
            return
        existing = self._open_lots(cur, holding.id)
        pool = pool_lots(existing + [Lot("new", date, quantity, cost_basis_per_unit)])
        cur.execute("DELETE FROM sql_investment_lots WHERE holding_id = ?", (holding.id,))
        cur.execute(
            "INSERT INTO sql_investment_lots (holding_id, date_acquired, quantity, cost_basis_per_unit, acquiring_tx_id) "
            "VALUES (?, ?, ?, ?, NULL)",
            (holding.id, pool.date_acquired, str(pool.quantity), str(pool.cost_basis_per_unit)),
        )

    def _normalize_price_currency(self, currency: Optional[str]) -> Optional[str]:
        """None for "quoted in the base currency" (blank input, or the base
        currency itself -- stored as NULL so there is one way to say it);
        otherwise the upper-cased 3-letter code. Raises ValueError on junk."""
        if currency is None or not str(currency).strip():
            return None
        code = normalize_currency(currency)
        if not (len(code) == 3 and code.isalpha()):
            raise ValueError(f"'{currency}' isn't a 3-letter currency code.")
        return None if code == self.gl.base_currency else code

    def set_price_currency(self, symbol: str, currency: Optional[str],
                           investment_account: Optional[str] = None) -> Tuple[bool, str]:
        """Say which currency this position's market price is quoted in
        (blank/None = base currency). Only affects valuation: cost basis,
        lots and the ledger are untouched."""
        holding, err = self._holding_or_error(symbol, investment_account)
        if holding is None:
            return False, err
        try:
            code = self._normalize_price_currency(currency)
        except ValueError as e:
            return False, str(e)
        conn, cur = self.gl._connect()
        try:
            cur.execute("UPDATE sql_investment_holdings SET price_currency = ? WHERE id = ?", (code, holding.id))
            conn.commit()
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            conn.close()
        shown = code or f"{self.gl.base_currency} (base)"
        return True, f"'{self._label(holding)}' prices are now quoted in {shown}."

    def set_cost_basis_method(self, symbol: str, new_method: str,
                              investment_account: Optional[str] = None) -> Tuple[bool, str]:
        """Change how future sales of a position are matched.

        Switching TO ACB merges the position's open lots into one pooled
        lot at their weighted-average cost (total cost is preserved
        exactly). That merge discards individual lot dates and costs, so
        it is recorded in an audit table and is NOT covered by Undo.
        Switching away from ACB leaves the pooled lot as it is -- a single
        lot -- and later sales follow the new method. Sales already
        recorded are never touched."""
        if new_method not in VALID_COST_BASIS_METHODS:
            return False, f"Invalid cost basis method '{new_method}'."
        holding, err = self._holding_or_error(symbol, investment_account)
        if holding is None:
            return False, err
        label = self._label(holding)
        if holding.cost_basis_method == new_method:
            return False, f"'{label}' already uses {new_method}."

        conn, cur = self.gl._connect()
        try:
            lots = self._open_lots(cur, holding.id)
            qty = sum((l.quantity for l in lots), ZERO)
            total_cost = sum((l.quantity * l.cost_basis_per_unit for l in lots), ZERO)
            pooled_count = 0
            if new_method == "ACB" and len(lots) > 1:
                pool = pool_lots(lots)
                cur.execute("DELETE FROM sql_investment_lots WHERE holding_id = ?", (holding.id,))
                cur.execute(
                    "INSERT INTO sql_investment_lots (holding_id, date_acquired, quantity, cost_basis_per_unit, acquiring_tx_id) "
                    "VALUES (?, ?, ?, ?, NULL)",
                    (holding.id, pool.date_acquired, str(pool.quantity), str(pool.cost_basis_per_unit)),
                )
                pooled_count = len(lots)
            cur.execute("UPDATE sql_investment_holdings SET cost_basis_method = ? WHERE id = ?",
                        (new_method, holding.id))
            cur.execute(
                "INSERT INTO sql_investment_method_changes "
                "(holding_id, changed_at, from_method, to_method, lots_pooled, quantity, total_cost_basis) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (holding.id, _datetime.now().isoformat(timespec="seconds"), holding.cost_basis_method,
                 new_method, pooled_count, str(qty), str(total_cost)),
            )
            conn.commit()
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            conn.close()
        note = f" Merged {pooled_count} open lots into one average-cost lot." if pooled_count else ""
        return True, f"'{label}' now uses {new_method}.{note}"

    def get_open_lots(self, symbol: str, investment_account: Optional[str] = None) -> List[Lot]:
        holding = self.get_holding(symbol, investment_account)
        if holding is None:
            raise InvestmentEngineError(f"Unknown holding '{symbol}'.")
        conn, cur = self.gl._connect()
        try:
            return self._open_lots(cur, holding.id)
        finally:
            conn.close()

    def get_quantity_held(self, symbol: str, investment_account: Optional[str] = None) -> Decimal:
        return sum((lot.quantity for lot in self.get_open_lots(symbol, investment_account)), ZERO)

    # ---------------------------------------------------------------
    # Undo log (append-only -- see void_last_transaction())
    # ---------------------------------------------------------------

    @staticmethod
    def _acquiring_tx_ids(cur, holding_id: int) -> Dict[str, Optional[int]]:
        """lot id (as the str form Lot.id uses) -> ledger tx that acquired it."""
        cur.execute("SELECT id, acquiring_tx_id FROM sql_investment_lots WHERE holding_id = ?", (holding_id,))
        return {str(r[0]): r[1] for r in cur.fetchall()}

    @staticmethod
    def _serialize_lots(lots: List[Lot], acq_tx: Optional[Dict[str, Optional[int]]] = None) -> str:
        rows = []
        for l in lots:
            d = {"date_acquired": l.date_acquired, "quantity": str(l.quantity),
                 "cost_basis_per_unit": str(l.cost_basis_per_unit)}
            if acq_tx is not None:
                d["acquiring_tx_id"] = acq_tx.get(l.id)
            rows.append(d)
        return json.dumps(rows)

    @staticmethod
    def _deserialize_acquiring_tx_ids(raw: str) -> List[Optional[int]]:
        """Parallel to _deserialize_lots(); None for snapshots written
        before acquiring_tx_id was carried."""
        return [d.get("acquiring_tx_id") for d in json.loads(raw)]

    @staticmethod
    def _deserialize_lots(raw: str) -> List[Lot]:
        data = json.loads(raw)
        return [
            Lot(id="restored", date_acquired=d["date_acquired"],
                quantity=Decimal(d["quantity"]), cost_basis_per_unit=Decimal(d["cost_basis_per_unit"]))
            for d in data
        ]

    def _log_undo_snapshot(self, cur, holding_id: int, tx_id: Optional[int], action: str, lots_before: List[Lot]) -> Optional[int]:
        """Returns the new log row's id (None if nothing was logged).
        Pass tx_id=NO_LEDGER_TX for actions that touch only the lot
        table (splits) -- they still need an undo entry so LIFO undo
        ordering stays correct relative to buys/sells around them."""
        if tx_id is None:
            # No transaction id to reverse later means nothing for
            # void_last_transaction to act on -- don't log a dead entry.
            return None
        cur.execute(
            "INSERT INTO sql_investment_tx_log (holding_id, tx_id, action, lots_before) VALUES (?, ?, ?, ?)",
            (holding_id, tx_id, action,
             self._serialize_lots(lots_before, self._acquiring_tx_ids(cur, holding_id))),
        )
        return cur.lastrowid
    # ---------------------------------------------------------------
    # Buy / Sell / Dividends
    # ---------------------------------------------------------------

    def buy(self, symbol: str, date: str, quantity: Decimal, price_per_unit: Decimal,
            cash_account: str, fees: Decimal = ZERO, description: Optional[str] = None,
            fx_rate: Optional[Decimal] = None, fx_rate_source: Optional[str] = None,
            investment_account: Optional[str] = None) -> Tuple[bool, str]:
        """Record a purchase: money out of `cash_account`, units and
        cost basis into the holding's lot table. Fees are folded into
        the lot's cost basis (standard treatment; not separately
        deductible against the same disposal).

        `price_per_unit` and `fees` are in the CASH ACCOUNT's currency. If
        that account is foreign they are converted to the base currency at
        the rate for `date` (or `fx_rate`, base units per 1 unit of the
        account's currency); the lot's cost basis is the converted base
        amount."""
        holding, err = self._holding_or_error(symbol, investment_account)
        if holding is None:
            return False, err + " Call add_holding() first."
        if quantity <= ZERO:
            return False, "Quantity must be positive."
        if price_per_unit < ZERO or fees < ZERO:
            return False, "Price and fees cannot be negative."

        total_native = (quantity * price_per_unit) + fees
        try:
            total_cost, fx = self._cash_leg(cash_account, total_native, date, fx_rate, fx_rate_source)
        except ValueError as e:
            return False, str(e)
        ccy = f" {fx.currency}" if fx else ""
        desc = description or f"Buy {quantity} {self._label(holding)} @ {price_per_unit}{ccy}"

        ok, msg = self.gl.record_transaction(
            date, desc,
            [(holding.account_name, total_cost, ZERO), (cash_account, ZERO, total_cost, fx)],
        )
        if not ok:
            return False, msg

        tx = self.gl.get_last_transaction()
        cost_basis_per_unit = total_cost / quantity

        conn, cur = self.gl._connect()
        try:
            lots_before = self._open_lots(cur, holding.id)
            self._log_undo_snapshot(cur, holding.id, tx.id if tx else None, "buy", lots_before)
            self._insert_acquired_lot(cur, holding, date, quantity, cost_basis_per_unit, tx.id if tx else None)
            self._log_acquisition(cur, holding.id, tx.id if tx else None, date, quantity, "buy")
            conn.commit()
            return True, f"Bought {quantity} {symbol}."
        except Exception as e:
            conn.rollback()
            # Ledger side already posted -- surface this loudly rather
            # than leaving a silent quantity/dollar mismatch.
            logger.error(f"InvestmentEngine: ledger posted buy for '{symbol}' but lot insert failed: {e}")
            return False, f"Ledger entry posted but lot tracking failed: {e}"
        finally:
            conn.close()

    def sell(self, symbol: str, date: str, quantity: Decimal, price_per_unit: Decimal,
              cash_account: str, fees: Decimal = ZERO,
              specific_selections: Optional[List[Tuple[str, Decimal]]] = None,
              description: Optional[str] = None,
              fx_rate: Optional[Decimal] = None, fx_rate_source: Optional[str] = None,
              investment_account: Optional[str] = None) -> Tuple[bool, str]:
        """Record a disposal. `price_per_unit` and `fees` are in the cash
        account's currency; for a foreign account, proceeds are converted
        to base at the rate for `date` (or `fx_rate`) and the realized
        gain is computed entirely in base against base cost basis.
 Consumes open lots per the holding's
        cost-basis method (or `specific_selections`, an explicit
        [(lot_id, quantity), ...] override for a SPECIFIC-method
        holding), posts the cash/asset/gain-or-loss entry, then
        persists the updated lot state and a realized-gain log row."""
        holding, err = self._holding_or_error(symbol, investment_account)
        if holding is None:
            return False, err
        if quantity <= ZERO:
            return False, "Quantity must be positive."
        if price_per_unit < ZERO or fees < ZERO:
            return False, "Price and fees cannot be negative."

        if specific_selections is not None and holding.cost_basis_method == "ACB":
            return False, f"'{symbol}' uses ACB (average cost), so specific lots don't apply to it."
        if specific_selections is not None:
            selected = sum((q for _lot_id, q in specific_selections), ZERO)
            if selected != quantity:
                return False, (
                    f"The selected lots total {selected} units but the sale quantity is {quantity}; "
                    f"they must match."
                )

        conn, cur = self.gl._connect()
        try:
            open_lots = self._open_lots(cur, holding.id)
            acq_tx = self._acquiring_tx_ids(cur, holding.id)
        finally:
            conn.close()

        # Fees reduce net proceeds per unit; keeps consumption math in
        # dollars-per-unit terms consistent with how buy() folds fees
        # into cost basis per unit.
        gross_native = (quantity * price_per_unit) - fees
        try:
            gross_base, fx = self._cash_leg(cash_account, gross_native, date, fx_rate, fx_rate_source)
        except ValueError as e:
            return False, str(e)
        if fx is not None:
            net_proceeds_per_unit = gross_base / quantity
        else:
            net_proceeds_per_unit = price_per_unit - (fees / quantity)

        try:
            if specific_selections is not None:
                match = consume_specific_lots(open_lots, specific_selections, net_proceeds_per_unit)
            elif holding.cost_basis_method == "FIFO":
                match = consume_fifo(open_lots, quantity, net_proceeds_per_unit)
            elif holding.cost_basis_method == "ACB":
                match = consume_average(open_lots, quantity, net_proceeds_per_unit)
            else:
                return False, (
                    f"Holding '{symbol}' uses SPECIFIC-lot identification; "
                    f"specific_selections is required."
                )
        except LotMatcherError as e:
            return False, str(e)

        # Round proceeds and cost basis to cents FIRST (matching the
        # ledger's own money() convention), then derive gain as their
        # difference -- rather than rounding all three independently.
        # Fees rarely divide evenly across quantity (e.g. $4.95 fee /
        # 15 units), so match.total_cost_basis and
        # match.total_realized_gain can carry more than 2 decimal
        # places; rounding gain separately from proceeds/cost_basis
        # can drift a cent from what the other two lines sum to,
        # which the ledger's balance check correctly rejects.
        cost_basis = match.total_cost_basis.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        gross_proceeds = gross_base.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        gain = gross_proceeds - cost_basis
        lot_rows = self._allocate_to_lots(match, cost_basis, gross_proceeds, acq_tx,
                                          pooled=(holding.cost_basis_method == "ACB"))

        lines = [
            (cash_account, gross_proceeds, ZERO, fx),
            (holding.account_name, ZERO, cost_basis),
        ]
        if gain > ZERO:
            lines.append((REALIZED_GAINS_ACCOUNT, ZERO, gain))
        elif gain < ZERO:
            lines.append((REALIZED_LOSSES_ACCOUNT, -gain, ZERO))

        desc = description or f"Sell {quantity} {self._label(holding)} @ {price_per_unit}{' ' + fx.currency if fx else ''}"
        ok, msg = self.gl.record_transaction(date, desc, lines)
        if not ok:
            return False, msg

        tx = self.gl.get_last_transaction()

        conn, cur = self.gl._connect()
        try:
            # Log the pre-disposal snapshot (open_lots, captured above
            # before any consumption math ran) before mutating anything,
            # so void_last_transaction() can restore exactly this.
            self._log_undo_snapshot(cur, holding.id, tx.id if tx else None, "sell", open_lots)
            # Replace this holding's lot rows wholesale with the
            # post-disposal state. Simplest correct approach -- avoids
            # juggling which original row id survives a partial
            # consumption vs. a full one.
            cur.execute("DELETE FROM sql_investment_lots WHERE holding_id = ?", (holding.id,))
            for lot in match.remaining_lots:
                cur.execute(
                    "INSERT INTO sql_investment_lots (holding_id, date_acquired, quantity, cost_basis_per_unit, acquiring_tx_id) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (holding.id, lot.date_acquired, str(lot.quantity), str(lot.cost_basis_per_unit),
                     acq_tx.get(lot.id)),
                )
            cur.execute(
                "INSERT INTO sql_investment_realized (holding_id, date, quantity, cost_basis, proceeds, realized_gain, disposing_tx_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (holding.id, date, str(quantity), str(cost_basis), str(gross_proceeds), str(gain), tx.id if tx else None),
            )
            realized_id = cur.lastrowid
            for lr in lot_rows:
                cur.execute(
                    "INSERT INTO sql_investment_realized_lots "
                    "(realized_id, date_acquired, quantity, cost_basis, proceeds, realized_gain, acquiring_tx_id, pooled) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (realized_id, lr["date_acquired"], str(lr["quantity"]), str(lr["cost_basis"]),
                     str(lr["proceeds"]), str(lr["realized_gain"]), lr["acquiring_tx_id"],
                     1 if lr["pooled"] else 0),
                )
            conn.commit()
            return True, f"Sold {quantity} {symbol} (realized {'gain' if gain >= ZERO else 'loss'} {abs(gain)})."
        except Exception as e:
            conn.rollback()
            logger.error(f"InvestmentEngine: ledger posted sale for '{symbol}' but lot update failed: {e}")
            return False, f"Ledger entry posted but lot tracking failed: {e}"
        finally:
            conn.close()

    @staticmethod
    def _allocate_to_lots(match, cost_total: Decimal, proceeds_total: Decimal,
                          acq_tx: Dict[str, Optional[int]], pooled: bool = False) -> List[dict]:
        """Split a sale's cent-rounded cost and proceeds across the lots
        it consumed, so the per-lot rows sum EXACTLY to the sale's own
        totals (and therefore to what was posted to the ledger).

        Cumulative rounding: each lot gets round(running true total) minus
        what was already handed out, so no lot is ever more than a cent
        from its true share, and the last lot is pinned to the sale's
        totals -- the usual "dump the remainder on one line" without
        letting that line absorb many cents of drift."""
        cents = Decimal("0.01")
        rows: List[dict] = []
        run_cost = run_proc = ZERO
        prev_cost = prev_proc = ZERO
        last = len(match.consumptions) - 1
        for i, c in enumerate(match.consumptions):
            run_cost += c.cost_basis
            run_proc += c.proceeds
            if i == last:
                cum_cost, cum_proc = cost_total, proceeds_total
            else:
                cum_cost = run_cost.quantize(cents, rounding=ROUND_HALF_UP)
                cum_proc = run_proc.quantize(cents, rounding=ROUND_HALF_UP)
            cost = cum_cost - prev_cost
            proceeds = cum_proc - prev_proc
            rows.append({
                "date_acquired": c.date_acquired,
                "quantity": c.quantity,
                "cost_basis": cost,
                "proceeds": proceeds,
                "realized_gain": proceeds - cost,
                "acquiring_tx_id": acq_tx.get(c.lot_id),
                "pooled": pooled,
            })
            prev_cost, prev_proc = cum_cost, cum_proc
        return rows

    def _ensure_ledger_account(self, name: str, acc_type: str, report_line: str) -> Tuple[bool, str]:
        """Create a ledger account on first use (so a user who never records
        interest never sees an empty 'Interest Income' account)."""
        if name in self.gl.accounts:
            return True, ""
        ok, msg = self.gl.create_account(name, acc_type, report_line)
        if not ok:
            return False, (
                f"Could not create the '{name}' account ({msg}). If the report line '{report_line}' is "
                f"unknown, add the investment report lines to REPORT_LINE_METADATA in ledger.py."
            )
        return True, ""

    def record_distribution(self, symbol: str, date: str, amount: Decimal, cash_account: str,
                            dist_type: str = "dividend", withholding_tax: Decimal = ZERO,
                            description: Optional[str] = None,
                            fx_rate: Optional[Decimal] = None, fx_rate_source: Optional[str] = None,
                            investment_account: Optional[str] = None) -> Tuple[bool, str]:
        """A cash distribution: dividend (generic, eligible or non-eligible),
        interest, capital gain distribution or foreign income. Money in,
        no lot/cost-basis effect (use record_return_of_capital() for ROC,
        and record_dividend_reinvestment() when it was reinvested).

        `amount` is the GROSS distribution in the cash account's currency
        and `withholding_tax` the part withheld at source (same currency);
        cash received is the difference. The ledger gets: cash (net),
        withholding tax expense, and income (gross) -- so reported income
        is the gross figure and the tax paid is visible separately. A
        foreign amount is converted at the rate for `date` (or `fx_rate`);
        withholding is derived as gross minus net in base so the entry
        always balances to the cent."""
        info = DISTRIBUTION_TYPES.get(dist_type)
        if info is None:
            if dist_type == RETURN_OF_CAPITAL:
                return False, "Use record_return_of_capital() for a return of capital."
            return False, f"Unknown distribution type '{dist_type}'."
        label, income_account, income_line = info
        holding, err = self._holding_or_error(symbol, investment_account)
        if holding is None:
            return False, err
        if amount <= ZERO:
            return False, f"{label} amount must be positive."
        if withholding_tax < ZERO or withholding_tax >= amount:
            return False, "Withholding tax must be zero or more, and less than the gross amount."

        try:
            net_base, fx = self._cash_leg(cash_account, amount - withholding_tax, date, fx_rate, fx_rate_source)
            if withholding_tax > ZERO:
                gross_base, _ = self._cash_leg(cash_account, amount, date, fx_rate, fx_rate_source)
            else:
                gross_base = net_base
        except ValueError as e:
            return False, str(e)
        withheld_base = gross_base - net_base

        ok, msg = self._ensure_ledger_account(income_account, "Revenue", income_line)
        if not ok:
            return False, msg
        if withheld_base > ZERO:
            ok, msg = self._ensure_ledger_account(WITHHOLDING_TAX_ACCOUNT, "Expense", WITHHOLDING_TAX_REPORT_LINE)
            if not ok:
                return False, msg

        note = f" ({amount} {fx.currency})" if fx else ""
        if withholding_tax > ZERO:
            note += f" [withholding {withholding_tax}]"
        desc = description or f"{label}: {self._label(holding)}{note}"
        lines = [(cash_account, net_base, ZERO, fx), (income_account, ZERO, gross_base)]
        if withheld_base > ZERO:
            lines.append((WITHHOLDING_TAX_ACCOUNT, withheld_base, ZERO))
        ok, msg = self.gl.record_transaction(date, desc, lines)
        if not ok:
            return False, msg

        # No lot-table effect, so lots_before is just the current
        # (unchanged) state -- logged anyway so void_last_transaction()
        # can still reverse the ledger side in the correct LIFO order
        # relative to any buys/sells on this same holding.
        tx = self.gl.get_last_transaction()
        conn, cur = self.gl._connect()
        try:
            lots_before = self._open_lots(cur, holding.id)
            self._log_undo_snapshot(cur, holding.id, tx.id if tx else None, "dividend", lots_before)
            if tx:
                cur.execute(
                    "INSERT INTO sql_investment_distributions "
                    "(holding_id, tx_id, date, dist_type, gross_amount, withholding_tax, net_amount, reinvested) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 0)",
                    (holding.id, tx.id, date, dist_type, str(gross_base), str(withheld_base), str(net_base)),
                )
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"InvestmentEngine: ledger posted {dist_type} for '{symbol}' but the follow-up records failed: {e}")
            return True, (f"{label} recorded in the ledger, but its distribution record / undo entry "
                          f"could not be saved ({e}); it won't appear in distribution reports or be undoable here.")
        finally:
            conn.close()
        return True, f"{label} of {amount} recorded for {symbol}."

    def record_dividend(self, symbol: str, date: str, amount: Decimal, cash_account: str,
                         description: Optional[str] = None,
                         fx_rate: Optional[Decimal] = None, fx_rate_source: Optional[str] = None,
                         investment_account: Optional[str] = None,
                         dist_type: str = "dividend", withholding_tax: Decimal = ZERO) -> Tuple[bool, str]:
        """Cash dividend -- a thin wrapper over record_distribution() that
        keeps the original signature (new arguments are optional and last).
        For a dividend that was reinvested instead of paid out, use
        record_dividend_reinvestment()."""
        return self.record_distribution(
            symbol, date, amount, cash_account, dist_type=dist_type, withholding_tax=withholding_tax,
            description=description, fx_rate=fx_rate, fx_rate_source=fx_rate_source,
            investment_account=investment_account,
        )

    def record_return_of_capital(self, symbol: str, date: str, amount: Decimal, cash_account: str,
                                 description: Optional[str] = None,
                                 fx_rate: Optional[Decimal] = None, fx_rate_source: Optional[str] = None,
                                 investment_account: Optional[str] = None) -> Tuple[bool, str]:
        """A return of capital: cash paid out that is NOT income -- it
        reduces cost basis instead.

        Every unit that was held on `date` received the same amount, so the
        reduction is the same per unit across lots (an ACB position has one
        pooled lot, so it is simply that lot's average). Where a lot's
        basis is smaller than its share of the payment, its basis stops at
        zero and the EXCESS is a deemed capital gain: it is credited to
        Realized Gains, recorded as a realized row of kind 'roc_excess',
        and so reaches gain reports like any other gain.

        Ledger: cash dr; the holding's asset account cr (the basis
        reduction); Realized Gains cr (any excess). Undoable like any
        other action, which restores the lots and removes the deemed gain.

        Refused (undo first, then re-enter in order) when a sale of this
        holding on/after `date` is already recorded -- that sale used the
        pre-reduction basis and can't be adjusted retroactively -- and,
        for ACB, when the pool includes purchases made after `date`."""
        holding, err = self._holding_or_error(symbol, investment_account)
        if holding is None:
            return False, err
        if amount <= ZERO:
            return False, "Return of capital amount must be positive."
        try:
            base_amount, fx = self._cash_leg(cash_account, amount, date, fx_rate, fx_rate_source)
        except ValueError as e:
            return False, str(e)

        conn, cur = self.gl._connect()
        try:
            lots = self._open_lots(cur, holding.id)
            cur.execute(
                "SELECT 1 FROM sql_investment_realized WHERE holding_id = ? AND kind = 'sale' AND date >= ? LIMIT 1",
                (holding.id, date),
            )
            later_sale = cur.fetchone() is not None
        finally:
            conn.close()
        if later_sale:
            return False, (
                f"A sale of '{symbol}' dated on or after {date} is already recorded; it used the cost basis "
                f"from before this return of capital. Undo it, record the return of capital, then re-enter the sale."
            )
        if holding.cost_basis_method == "ACB" and any(l.date_acquired > date for l in lots):
            return False, (
                f"'{symbol}' uses ACB and its pooled cost includes purchases made after {date}, so the return of "
                f"capital can't be applied to just the shares held then. Undo the later purchases, record the "
                f"return of capital, then re-enter them."
            )
        eligible = [l for l in lots if l.date_acquired <= date and l.quantity > ZERO]
        eligible_qty = sum((l.quantity for l in eligible), ZERO)
        if eligible_qty <= ZERO:
            return False, f"No units of '{symbol}' were held on {date}."

        per_unit = base_amount / eligible_qty
        new_costs = {}
        excess = ZERO
        for lot in eligible:
            new_cpu = lot.cost_basis_per_unit - per_unit
            if new_cpu < ZERO:
                excess += (-new_cpu) * lot.quantity
                new_cpu = ZERO
            new_costs[lot.id] = new_cpu
        cents = Decimal("0.01")
        excess_cents = min(excess.quantize(cents, rounding=ROUND_HALF_UP), base_amount)
        reduction = base_amount - excess_cents

        if excess_cents > ZERO:
            ok, msg = self._ensure_ledger_account(REALIZED_GAINS_ACCOUNT, "Revenue", REALIZED_GAINS_REPORT_LINE)
            if not ok:
                return False, msg
        desc = description or (f"Return of capital: {self._label(holding)}"
                               f"{' (' + str(amount) + ' ' + fx.currency + ')' if fx else ''}")
        lines = [(cash_account, base_amount, ZERO, fx)]
        if reduction > ZERO:
            lines.append((holding.account_name, ZERO, reduction))
        if excess_cents > ZERO:
            lines.append((REALIZED_GAINS_ACCOUNT, ZERO, excess_cents))
        ok, msg = self.gl.record_transaction(date, desc, lines)
        if not ok:
            return False, msg

        tx = self.gl.get_last_transaction()
        conn, cur = self.gl._connect()
        try:
            self._log_undo_snapshot(cur, holding.id, tx.id if tx else None, "roc", lots)
            for lot_id, new_cpu in new_costs.items():
                cur.execute("UPDATE sql_investment_lots SET cost_basis_per_unit = ? WHERE id = ?",
                            (str(new_cpu), int(lot_id)))
            if excess_cents > ZERO:
                cur.execute(
                    "INSERT INTO sql_investment_realized "
                    "(holding_id, date, quantity, cost_basis, proceeds, realized_gain, disposing_tx_id, kind) "
                    "VALUES (?, ?, '0', '0.00', ?, ?, ?, 'roc_excess')",
                    (holding.id, date, str(excess_cents), str(excess_cents), tx.id if tx else None),
                )
            if tx:
                cur.execute(
                    "INSERT INTO sql_investment_distributions "
                    "(holding_id, tx_id, date, dist_type, gross_amount, withholding_tax, net_amount, "
                    "basis_reduction, excess_gain, reinvested) VALUES (?, ?, ?, ?, ?, '0.00', ?, ?, ?, 0)",
                    (holding.id, tx.id, date, RETURN_OF_CAPITAL, str(base_amount), str(base_amount),
                     str(reduction), str(excess_cents)),
                )
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"InvestmentEngine: ledger posted ROC for '{symbol}' but lot update failed: {e}")
            return False, (f"The ledger entry was posted but updating cost basis failed ({e}). "
                           f"Undo is not available for this entry; check this holding's lots manually.")
        finally:
            conn.close()
        msg = f"Return of capital of {amount} recorded for {symbol}; cost basis reduced by {reduction}."
        if excess_cents > ZERO:
            msg += f" {excess_cents} exceeded the remaining basis and was recorded as a capital gain."
        return True, msg

    def _fetch_tx_for_undo(self, tx_id: int):
        """Reads the original transaction's CURRENT state directly --
        date, description, reconciled flag, is_voided flag, and lines
        -- so void_last_transaction() can build a correct offsetting
        entry and enforce the same reconciled/period-lock protections
        the ledger's own void/edit methods enforce, without calling
        those methods (see the note on why: ledger.py's
        void_transaction() currently double-reverses balances rather
        than zeroing them out -- marks the original excluded AND posts
        a flipped entry, when only one of those should happen. Flagged
        separately for a core-ledger fix; this engine works around it
        by never calling void_transaction() itself)."""
        conn, cur = self.gl._connect()
        try:
            cur.execute(
                "SELECT date, description, reconciled, is_voided FROM sql_transactions WHERE id = ?",
                (tx_id,),
            )
            row = cur.fetchone()
            if row is None:
                return None
            date, description, reconciled, is_voided = row
            cur.execute(self.gl._LINE_SELECT_SQL, (tx_id,))
            # Lines come back as ledger TransactionLine objects, so a foreign-
            # currency cash leg keeps its native amount and rate -- the undo
            # reverses it at exactly the rate it was posted at.
            lines = [self.gl._line_from_row(r) for r in cur.fetchall()]
            return {"date": date, "description": description, "reconciled": bool(reconciled),
                    "is_voided": bool(is_voided), "lines": lines}
        finally:
            conn.close()

    def void_last_transaction(self, symbol: str, investment_account: Optional[str] = None) -> Tuple[bool, str]:
        """Reverses the most recent not-yet-undone buy/sell/distribution/DRIP/return of capital/split/superficial-loss adjustment for
        this holding, strictly in LIFO order -- if a newer transaction
        exists for the same holding, that one must be undone first.
        This is the ONLY supported way to remove or correct an
        investment-engine transaction; the generic ledger's
        void_transaction()/edit_transaction() refuse these transactions
        outright (see ledger.py's _investment_crypto_lock_message) to
        prevent quantity/cost-basis from silently desyncing from the
        dollar amounts posted to the ledger.

        Reverses the dollar posting by recording a plain, ordinary
        offsetting entry (dr/cr swapped from the original) via
        record_transaction() -- the same well-tested mechanism
        buy()/sell()/record_dividend() already use -- rather than
        calling the ledger's void_transaction(), which has a known bug
        (see module-level note) that would double the reversal instead
        of zeroing it out. The original transaction is left exactly as
        it was (not marked voided); the offsetting entry cancels it
        out arithmetically, and both remain visible in the ledger --
        consistent with the app's append-only ethos.

        Still respects reconciliation and period locks exactly as a
        direct void would: refuses if the original is reconciled (must
        be unreconciled first) or falls in a locked period. Then
        restores the lot table to the snapshot taken immediately
        before that action. If the dollar reversal fails for any
        reason, the lot table is left untouched.
        """
        holding, err = self._holding_or_error(symbol, investment_account)
        if holding is None:
            return False, err

        conn, cur = self.gl._connect()
        try:
            cur.execute(
                "SELECT id, tx_id, action, lots_before FROM sql_investment_tx_log "
                "WHERE holding_id = ? AND undone = 0 ORDER BY id DESC LIMIT 1",
                (holding.id,),
            )
            row = cur.fetchone()
        finally:
            conn.close()

        if row is None:
            return False, f"No undoable transactions recorded for '{symbol}'."
        log_id, tx_id, action, lots_before_json = row

        if action == "sell":
            # A loss on this sale that was added to a replacement position's cost base
            # can't simply vanish with the sale; the adjustment has to be undone first.
            conn, cur = self.gl._connect()
            try:
                cur.execute(
                    "SELECT t.target_holding_id FROM sql_investment_superficial_applied t "
                    "JOIN sql_investment_realized r ON t.realized_id = r.id WHERE r.disposing_tx_id = ? LIMIT 1",
                    (tx_id,),
                )
                blocking = cur.fetchone()
            finally:
                conn.close()
            if blocking is not None:
                target = self.get_holding_by_id(blocking[0])
                where = self._label(target) if target else "another holding"
                return False, (
                    f"The loss on this sale was added to the cost base of {where} as a superficial loss. "
                    f"Undo that adjustment first (most recent action on that holding), then undo the sale."
                )

        if tx_id != NO_LEDGER_TX:
            original = self._fetch_tx_for_undo(tx_id)
            if original is None:
                return False, f"Could not find the original transaction (id {tx_id}) to reverse."
            if original["is_voided"]:
                return False, "The original transaction has already been voided outside this undo feature; check it manually."
            if original["reconciled"]:
                return False, "Cannot undo a reconciled transaction. Unreconcile it first."

            lock_msg = self.gl.period_lock_violation(original["date"], [l.account_name for l in original["lines"]])
            if lock_msg:
                return False, lock_msg

            offsetting_lines = [(l.account_name, l.cr, l.dr, l.fx) for l in original["lines"]]
            ok, msg = self.gl.record_transaction(
                original["date"], f"UNDO: {original['description']}", offsetting_lines,
            )
            if not ok:
                return False, f"Could not reverse the ledger entry: {msg}"
        # else: a split -- no dollars were posted, so there is no
        # ledger entry to reverse; only the lot table needs restoring.

        conn, cur = self.gl._connect()
        try:
            if action in ("buy", "sell", "drip", "split", "roc", "sloss"):
                lots_before = self._deserialize_lots(lots_before_json)
                acq_ids = self._deserialize_acquiring_tx_ids(lots_before_json)
                cur.execute("DELETE FROM sql_investment_lots WHERE holding_id = ?", (holding.id,))
                for lot, acq in zip(lots_before, acq_ids):
                    cur.execute(
                        "INSERT INTO sql_investment_lots (holding_id, date_acquired, quantity, cost_basis_per_unit, acquiring_tx_id) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (holding.id, lot.date_acquired, str(lot.quantity), str(lot.cost_basis_per_unit), acq),
                    )
            if action in ("sell", "roc"):
                cur.execute(
                    "DELETE FROM sql_investment_realized_lots WHERE realized_id IN "
                    "(SELECT id FROM sql_investment_realized WHERE disposing_tx_id = ?)", (tx_id,))
                cur.execute("DELETE FROM sql_investment_realized WHERE disposing_tx_id = ?", (tx_id,))
            if action == "split":
                cur.execute("UPDATE sql_investment_corporate_actions SET undone = 1 WHERE log_id = ?", (log_id,))
            if tx_id != NO_LEDGER_TX:
                cur.execute("DELETE FROM sql_investment_distributions WHERE tx_id = ?", (tx_id,))
                cur.execute("DELETE FROM sql_investment_acquisitions WHERE tx_id = ?", (tx_id,))
                cur.execute("DELETE FROM sql_investment_superficial_applied WHERE tx_id = ?", (tx_id,))
            cur.execute("UPDATE sql_investment_tx_log SET undone = 1 WHERE id = ?", (log_id,))
            conn.commit()
            return True, f"Reversed the most recent {action} for '{symbol}'."
        except Exception as e:
            conn.rollback()
            logger.error(f"InvestmentEngine: ledger reversal succeeded for '{symbol}' but lot restore failed: {e}")
            return False, (
                f"The ledger entry was reversed, but restoring lot tracking failed ({e}). "
                f"Check this holding's lots manually before trusting its cost basis."
            )
        finally:
            conn.close()

    # ---------------------------------------------------------------
    # Corporate actions & reinvestment
    # ---------------------------------------------------------------

    def record_dividend_reinvestment(self, symbol: str, date: str, amount: Decimal,
                                      quantity: Decimal,
                                      description: Optional[str] = None,
                                      currency: Optional[str] = None,
                                      fx_rate: Optional[Decimal] = None,
                                      investment_account: Optional[str] = None,
                                      dist_type: str = "dividend",
                                      withholding_tax: Decimal = ZERO) -> Tuple[bool, str]:
        """A distribution that was reinvested rather than paid out (DRIP).

        Two things happen at once, which is why this isn't just buy():
          1. The distribution is income -- credited to the income account
             for its `dist_type` (the generic Dividend Income account by
             default, so existing callers are unchanged).
          2. The reinvested shares become a NEW lot dated `date` (or join
             the pool, for ACB), with cost basis equal to the amount that
             was actually reinvested: the gross distribution less any
             withholding tax taken at source.
        No cash account is touched: money never left the brokerage.

        `amount` is the GROSS distribution as reported by the broker (in
        `currency`, base if omitted); `withholding_tax` is the part taken
        at source (same currency); `quantity` is the (possibly fractional)
        shares bought. Basis is the net amount, so the ledger and lot
        table agree to the cent.
        """
        info = DISTRIBUTION_TYPES.get(dist_type)
        if info is None:
            return False, f"Unknown distribution type '{dist_type}'."
        label, income_account, income_line = info
        holding, err = self._holding_or_error(symbol, investment_account)
        if holding is None:
            return False, err
        if amount <= ZERO:
            return False, f"{label} amount must be positive."
        if quantity <= ZERO:
            return False, "Reinvested quantity must be positive."
        if withholding_tax < ZERO or withholding_tax >= amount:
            return False, "Withholding tax must be zero or more, and less than the gross amount."

        # `currency` (optional) is the currency the broker reported the
        # distribution in; no cash account exists to carry it, so it is
        # converted here and the native amount and rate are kept in the
        # description.
        cents = Decimal("0.01")
        try:
            gross, fx_note = self._amount_to_base(amount, currency, date, fx_rate)
            withheld = self._amount_to_base(withholding_tax, currency, date, fx_rate)[0] if withholding_tax > ZERO else ZERO
        except ValueError as e:
            return False, str(e)
        gross = gross.quantize(cents, rounding=ROUND_HALF_UP)
        withheld = withheld.quantize(cents, rounding=ROUND_HALF_UP)
        net = gross - withheld
        if gross <= ZERO or net <= ZERO:
            return False, f"{label} amount rounds to zero."

        ok, msg = self._ensure_ledger_account(income_account, "Revenue", income_line)
        if not ok:
            return False, msg
        if withheld > ZERO:
            ok, msg = self._ensure_ledger_account(WITHHOLDING_TAX_ACCOUNT, "Expense", WITHHOLDING_TAX_REPORT_LINE)
            if not ok:
                return False, msg

        desc = description or f"{label} reinvested: {quantity} {self._label(holding)}{fx_note}"
        lines = [(holding.account_name, net, ZERO), (income_account, ZERO, gross)]
        if withheld > ZERO:
            lines.append((WITHHOLDING_TAX_ACCOUNT, withheld, ZERO))
        ok, msg = self.gl.record_transaction(date, desc, lines)
        if not ok:
            return False, msg

        tx = self.gl.get_last_transaction()
        cost_basis_per_unit = net / quantity

        conn, cur = self.gl._connect()
        try:
            lots_before = self._open_lots(cur, holding.id)
            self._log_undo_snapshot(cur, holding.id, tx.id if tx else None, "drip", lots_before)
            self._insert_acquired_lot(cur, holding, date, quantity, cost_basis_per_unit, tx.id if tx else None)
            self._log_acquisition(cur, holding.id, tx.id if tx else None, date, quantity, "drip")
            if tx:
                cur.execute(
                    "INSERT INTO sql_investment_distributions "
                    "(holding_id, tx_id, date, dist_type, gross_amount, withholding_tax, net_amount, reinvested) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, 1)",
                    (holding.id, tx.id, date, dist_type, str(gross), str(withheld), str(net)),
                )
            conn.commit()
            return True, f"Reinvested {label.lower()} of {gross} into {quantity} {symbol}."
        except Exception as e:
            conn.rollback()
            logger.error(f"InvestmentEngine: ledger posted DRIP for '{symbol}' but lot insert failed: {e}")
            return False, f"Ledger entry posted but lot tracking failed: {e}"
        finally:
            conn.close()

    def record_stock_split(self, symbol: str, date: str, new_shares: Decimal,
                            old_shares: Decimal,
                            investment_account: Optional[str] = None) -> Tuple[bool, str]:
        """Apply a split of `new_shares` for every `old_shares` held
        (2-for-1 is new_shares=2, old_shares=1; a 1-for-10 reverse
        split is new_shares=1, old_shares=10).

        Each affected lot's quantity is multiplied by the ratio and its
        cost-basis-per-unit divided by it, so TOTAL cost basis is
        unchanged and nothing is a taxable event. Lot acquisition
        dates are untouched (FIFO order and holding period survive).

        `date` is the effective date. Only lots acquired BEFORE it are
        adjusted; a lot acquired on or after it is already in
        post-split units. If any sale on or after `date` has already
        been recorded, the split is refused: those sales consumed lots
        in the wrong units and must be undone first.

        Posts nothing to the ledger -- no dollars move. Undoable via
        void_last_transaction() like everything else. Fractional
        shares from a reverse split are kept as-is; cash-in-lieu is
        not modelled in v1.
        """
        holding, err = self._holding_or_error(symbol, investment_account)
        if holding is None:
            return False, err
        if new_shares <= ZERO or old_shares <= ZERO:
            return False, "Both sides of the split ratio must be positive."
        if new_shares == old_shares:
            return False, "A split ratio of 1-for-1 changes nothing."
        ratio = new_shares / old_shares

        conn, cur = self.gl._connect()
        try:
            open_lots = self._open_lots(cur, holding.id)
            cur.execute(
                "SELECT 1 FROM sql_investment_realized WHERE holding_id = ? AND date >= ? LIMIT 1",
                (holding.id, date),
            )
            later_sale = cur.fetchone() is not None
            # A split posts nothing to the ledger, so nothing else can
            # catch the same split being entered twice (e.g. the same
            # CSV imported twice) -- and a second one would compound.
            cur.execute(
                "SELECT 1 FROM sql_investment_corporate_actions "
                "WHERE holding_id = ? AND date = ? AND action = 'split' AND undone = 0 LIMIT 1",
                (holding.id, date),
            )
            duplicate = cur.fetchone() is not None
        finally:
            conn.close()

        if duplicate:
            return False, (
                f"A split for '{symbol}' on {date} is already recorded. If that was a mistake, "
                f"undo it first (Undo box), then record the correct one."
            )

        if later_sale:
            return False, (
                f"'{symbol}' already has a sale recorded on or after {date}. Those sales used "
                f"pre-split lots; undo them first, record the split, then re-enter them."
            )
        if holding.cost_basis_method == "ACB" and any(l.date_acquired >= date for l in open_lots):
            # The pool's date is its most recent addition. If that is on/after
            # the split date, the pool mixes pre- and post-split shares and
            # they can't be told apart any more.
            return False, (
                f"'{symbol}' uses ACB and its pooled cost includes purchases dated on or after {date}, "
                f"so a split on that date can't be applied cleanly. Undo the later purchases, record "
                f"the split, then re-enter them."
            )
        affected = [l for l in open_lots if l.date_acquired < date]
        if not affected:
            return False, f"No open lots of '{symbol}' were acquired before {date}, so there is nothing to split."

        conn, cur = self.gl._connect()
        try:
            log_id = self._log_undo_snapshot(cur, holding.id, NO_LEDGER_TX, "split", open_lots)
            for lot in affected:
                cur.execute(
                    "UPDATE sql_investment_lots SET quantity = ?, cost_basis_per_unit = ? WHERE id = ?",
                    (str(lot.quantity * ratio), str(lot.cost_basis_per_unit / ratio), int(lot.id)),
                )
            cur.execute(
                "INSERT INTO sql_investment_corporate_actions (holding_id, date, action, numerator, denominator, log_id) "
                "VALUES (?, ?, 'split', ?, ?, ?)",
                (holding.id, date, str(new_shares), str(old_shares), log_id),
            )
            conn.commit()
            return True, f"Applied {new_shares}-for-{old_shares} split to {len(affected)} lot(s) of {symbol}."
        except Exception as e:
            conn.rollback()
            logger.error(f"InvestmentEngine: split for '{symbol}' failed: {e}")
            return False, f"Split failed; no lots were changed: {e}"
        finally:
            conn.close()

    def get_corporate_actions(self, symbol: str, investment_account: Optional[str] = None) -> List[dict]:
        holding = self.get_holding(symbol, investment_account)
        if holding is None:
            raise InvestmentEngineError(f"Unknown holding '{symbol}'.")
        conn, cur = self.gl._connect()
        try:
            cur.execute(
                "SELECT date, action, numerator, denominator FROM sql_investment_corporate_actions "
                "WHERE holding_id = ? AND undone = 0 ORDER BY date, id",
                (holding.id,),
            )
            return [{"date": r[0], "action": r[1], "new_shares": Decimal(r[2]), "old_shares": Decimal(r[3])}
                    for r in cur.fetchall()]
        finally:
            conn.close()

    # ---------------------------------------------------------------
    # Reporting
    # ---------------------------------------------------------------

    def get_holdings_summary(self) -> List[dict]:
        """One row per position: symbol, brokerage account, tax status,
        quantity held, average cost basis per unit, and total cost basis
        -- the building blocks a UI table or the (future, deferred)
        combined portfolio view needs. Does not fetch live prices;
        that's price_fetch.py's job, kept deliberately separate."""
        summary = []
        conn, cur = self.gl._connect()
        try:
            for holding in self.list_holdings():
                lots = self._open_lots(cur, holding.id)
                qty = sum((l.quantity for l in lots), ZERO)
                cost_basis = sum((l.quantity * l.cost_basis_per_unit for l in lots), ZERO)
                avg_cost = (cost_basis / qty) if qty > ZERO else ZERO
                summary.append({
                    "holding_id": holding.id,
                    "symbol": holding.symbol,
                    "account_name": holding.account_name,
                    "investment_account": holding.investment_account,
                    "tax_status": holding.tax_status,
                    "cost_basis_method": holding.cost_basis_method,
                    "price_currency": holding.price_currency,
                    "quantity_held": qty,
                    "average_cost_per_unit": avg_cost,
                    "total_cost_basis": cost_basis,
                })
        finally:
            conn.close()
        return summary

    def get_realized_gains(self, start_date: Optional[str] = None, end_date: Optional[str] = None,
                           taxable_only: bool = False, include_lots: bool = False) -> List[dict]:
        """Realized gains/losses, oldest first. Each row carries its
        brokerage account and that account's tax status. Pass
        taxable_only=True for anything feeding a tax report: gains in
        sheltered accounts are tracked but not reportable.

        Lot detail: every row has `lot_count` (0 = detail unavailable,
        i.e. a sale recorded before lot detail existed) plus the
        earliest/latest acquisition date among the lots it consumed.
        include_lots=True also attaches `lots`, the per-lot breakdown."""
        conn, cur = self.gl._connect()
        try:
            query = (
                "SELECT r.id, h.symbol, r.date, r.quantity, r.cost_basis, r.proceeds, r.realized_gain, "
                "a.name, a.tax_status, COALESCE(l.n, 0), l.first_acq, l.last_acq, COALESCE(l.pooled_n, 0), r.kind "
                "FROM sql_investment_realized r "
                "JOIN sql_investment_holdings h ON r.holding_id = h.id "
                "JOIN sql_investment_accounts a ON h.investment_account_id = a.id "
                "LEFT JOIN (SELECT realized_id, COUNT(*) AS n, MIN(date_acquired) AS first_acq, "
                "                  MAX(date_acquired) AS last_acq, SUM(pooled) AS pooled_n "
                "           FROM sql_investment_realized_lots GROUP BY realized_id) l ON l.realized_id = r.id"
            )
            clauses, params = [], []
            if start_date:
                clauses.append("r.date >= ?")
                params.append(start_date)
            if end_date:
                clauses.append("r.date <= ?")
                params.append(end_date)
            if taxable_only:
                clauses.append("a.tax_status = 'taxable'")
            if clauses:
                query += " WHERE " + " AND ".join(clauses)
            query += " ORDER BY r.date, r.id"
            cur.execute(query, params)
            rows = [
                {
                    "id": row[0], "symbol": row[1], "date": row[2], "quantity": Decimal(row[3]),
                    "cost_basis": Decimal(row[4]), "proceeds": Decimal(row[5]),
                    "realized_gain": Decimal(row[6]),
                    "investment_account": row[7], "tax_status": row[8],
                    "kind": row[13],
                    "lot_count": row[9],
                    # Average-cost sales have no acquisition date to report.
                    "pooled": row[9] > 0 and row[12] == row[9],
                    "acquired_first": None if (row[9] > 0 and row[12] == row[9]) else row[10],
                    "acquired_last": None if (row[9] > 0 and row[12] == row[9]) else row[11],
                }
                for row in cur.fetchall()
            ]
            if include_lots:
                for r in rows:
                    r["lots"] = self._realized_lots(cur, r["id"])
            return rows
        finally:
            conn.close()

    @staticmethod
    def _realized_lots(cur, realized_id: int) -> List[dict]:
        cur.execute(
            "SELECT date_acquired, quantity, cost_basis, proceeds, realized_gain, acquiring_tx_id, pooled "
            "FROM sql_investment_realized_lots WHERE realized_id = ? ORDER BY date_acquired, id",
            (realized_id,),
        )
        return [
            {"date_acquired": r[0], "quantity": Decimal(r[1]), "cost_basis": Decimal(r[2]),
             "proceeds": Decimal(r[3]), "realized_gain": Decimal(r[4]), "acquiring_tx_id": r[5],
             "pooled": bool(r[6])}
            for r in cur.fetchall()
        ]

    def get_realized_lots(self, realized_id: int) -> List[dict]:
        """Per-lot breakdown of one realized sale (empty = unavailable)."""
        conn, cur = self.gl._connect()
        try:
            return self._realized_lots(cur, realized_id)
        finally:
            conn.close()

    @staticmethod
    def _days_held(acquired: str, sold: str) -> Optional[int]:
        try:
            return (_date.fromisoformat(sold) - _date.fromisoformat(acquired)).days
        except ValueError:
            return None

    def get_realized_lot_rows(self, start_date: Optional[str] = None, end_date: Optional[str] = None,
                              taxable_only: bool = False) -> List[dict]:
        """Flat, one-row-per-lot view of realized sales -- the shape a
        tax schedule or spreadsheet wants. Jurisdiction-free: it reports
        acquisition date, disposal date and days held, and leaves
        short/long-term (or any other classification) to the template
        layer. A sale with no lot detail comes through as a single row
        with `lot_detail` False and no acquisition date, never a
        guessed one."""
        out: List[dict] = []
        for sale in self.get_realized_gains(start_date, end_date, taxable_only, include_lots=True):
            base = {
                "symbol": sale["symbol"], "investment_account": sale["investment_account"],
                "tax_status": sale["tax_status"], "date_sold": sale["date"],
            }
            if sale["kind"] != "sale":
                # A deemed gain (return of capital over basis): no lots, no
                # acquisition date -- but not "unavailable" either.
                out.append({**base, "kind": sale["kind"], "pooled": False, "date_acquired": None,
                            "days_held": None, "quantity": sale["quantity"], "cost_basis": sale["cost_basis"],
                            "proceeds": sale["proceeds"], "realized_gain": sale["realized_gain"],
                            "lot_detail": False})
            elif sale["lots"]:
                for lot in sale["lots"]:
                    # A pooled (average-cost) row has no acquisition date or holding period.
                    out.append({**base, "kind": "sale", "pooled": lot["pooled"],
                                "date_acquired": None if lot["pooled"] else lot["date_acquired"],
                                "days_held": None if lot["pooled"] else self._days_held(lot["date_acquired"], sale["date"]),
                                "quantity": lot["quantity"], "cost_basis": lot["cost_basis"],
                                "proceeds": lot["proceeds"], "realized_gain": lot["realized_gain"],
                                "lot_detail": True})
            else:
                out.append({**base, "kind": "sale", "pooled": False, "date_acquired": None, "days_held": None,
                            "quantity": sale["quantity"], "cost_basis": sale["cost_basis"],
                            "proceeds": sale["proceeds"], "realized_gain": sale["realized_gain"],
                            "lot_detail": False})
        return out

    EXPORT_COLUMNS = (
        ("symbol", "Symbol"), ("investment_account", "Account"), ("tax_status", "Tax Status"),
        ("date_acquired", "Date Acquired"), ("date_sold", "Date Sold"), ("days_held", "Days Held"),
        ("quantity", "Quantity"), ("cost_basis", "Cost Basis"), ("proceeds", "Proceeds"),
        ("realized_gain", "Realized Gain"), ("lot_detail", "Lot Detail"),
    )

    def export_realized_lots_csv(self, path: str, start_date: Optional[str] = None,
                                 end_date: Optional[str] = None, taxable_only: bool = False) -> int:
        """Write get_realized_lot_rows() to `path` (UTF-8 with BOM so
        Excel opens it cleanly). Returns the number of data rows."""
        rows = self.get_realized_lot_rows(start_date, end_date, taxable_only)
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow([header for _key, header in self.EXPORT_COLUMNS])
            for r in rows:
                values = []
                for key, _header in self.EXPORT_COLUMNS:
                    v = r[key]
                    if key == "lot_detail":
                        if r["kind"] == "roc_excess":
                            v = "deemed gain (ROC excess)"
                        else:
                            v = "pooled (ACB)" if r["pooled"] else ("yes" if v else "unavailable")
                    values.append("" if v is None else str(v))
                writer.writerow(values)
        return len(rows)

    # ---------------------------------------------------------------
    # Distribution reporting
    # ---------------------------------------------------------------

    def get_distributions(self, start_date: Optional[str] = None, end_date: Optional[str] = None,
                          taxable_only: bool = False, dist_type: Optional[str] = None) -> List[dict]:
        """Distributions and returns of capital, oldest first. Amounts are in
        base currency. `gross_amount` is what was declared; `net_amount`
        what reached the account after `withholding_tax`. For a return of
        capital `basis_reduction` is the cost basis it removed and
        `excess_gain` any part recognised as a capital gain. Pass
        taxable_only=True for anything feeding a tax report."""
        conn, cur = self.gl._connect()
        try:
            query = (
                "SELECT d.id, h.symbol, a.name, a.tax_status, d.date, d.dist_type, d.gross_amount, "
                "d.withholding_tax, d.net_amount, d.basis_reduction, d.excess_gain, d.reinvested "
                "FROM sql_investment_distributions d "
                "JOIN sql_investment_holdings h ON d.holding_id = h.id "
                "JOIN sql_investment_accounts a ON h.investment_account_id = a.id"
            )
            clauses, params = [], []
            if start_date:
                clauses.append("d.date >= ?")
                params.append(start_date)
            if end_date:
                clauses.append("d.date <= ?")
                params.append(end_date)
            if taxable_only:
                clauses.append("a.tax_status = 'taxable'")
            if dist_type:
                clauses.append("d.dist_type = ?")
                params.append(dist_type)
            if clauses:
                query += " WHERE " + " AND ".join(clauses)
            query += " ORDER BY d.date, d.id"
            cur.execute(query, params)
            return [
                {
                    "id": r[0], "symbol": r[1], "investment_account": r[2], "tax_status": r[3], "date": r[4],
                    "dist_type": r[5], "label": DISTRIBUTION_LABELS.get(r[5], r[5]),
                    "gross_amount": Decimal(r[6]), "withholding_tax": Decimal(r[7]), "net_amount": Decimal(r[8]),
                    "basis_reduction": Decimal(r[9]), "excess_gain": Decimal(r[10]), "reinvested": bool(r[11]),
                }
                for r in cur.fetchall()
            ]
        finally:
            conn.close()

    def get_distribution_totals(self, start_date: Optional[str] = None, end_date: Optional[str] = None,
                                taxable_only: bool = False) -> Dict[str, dict]:
        """Totals per distribution type: count, gross, withholding_tax, net,
        basis_reduction, excess_gain. Only types that occur are present."""
        totals: Dict[str, dict] = {}
        for d in self.get_distributions(start_date, end_date, taxable_only):
            t = totals.setdefault(d["dist_type"], {
                "label": d["label"], "count": 0, "gross": ZERO, "withholding_tax": ZERO,
                "net": ZERO, "basis_reduction": ZERO, "excess_gain": ZERO,
            })
            t["count"] += 1
            t["gross"] += d["gross_amount"]
            t["withholding_tax"] += d["withholding_tax"]
            t["net"] += d["net_amount"]
            t["basis_reduction"] += d["basis_reduction"]
            t["excess_gain"] += d["excess_gain"]
        return totals

    def _backfill_legacy_distributions(self):
        """One-time: give dividends and DRIPs recorded BEFORE distribution
        records existed a structured row, rebuilt from their ledger entries
        (generic 'dividend' type, no withholding -- that is all they could
        have been). Skips entries that were undone or voided, and never
        duplicates a row. A done-once marker is set so this runs a single
        time per database."""
        conn, cur = self.gl._connect()
        try:
            if get_version(cur, DISTRIBUTION_BACKFILL_KEY) is not None:
                return
            cur.execute(
                "SELECT holding_id, tx_id, action FROM sql_investment_tx_log "
                "WHERE action IN ('dividend', 'drip') AND undone = 0 AND tx_id != ? ORDER BY id",
                (NO_LEDGER_TX,),
            )
            candidates = cur.fetchall()
            cur.execute("SELECT tx_id FROM sql_investment_distributions")
            already = {r[0] for r in cur.fetchall()}
        finally:
            conn.close()

        rows = []
        for holding_id, tx_id, action in candidates:
            if tx_id in already:
                continue
            original = self._fetch_tx_for_undo(tx_id)
            if original is None or original["is_voided"]:
                continue
            gross = sum((l.cr for l in original["lines"] if l.account_name == DIVIDEND_INCOME_ACCOUNT), ZERO)
            if gross <= ZERO:
                continue
            rows.append((holding_id, tx_id, original["date"], str(gross), str(gross), 1 if action == "drip" else 0))

        conn, cur = self.gl._connect()
        try:
            for holding_id, tx_id, date, gross, net, reinvested in rows:
                cur.execute(
                    "INSERT INTO sql_investment_distributions "
                    "(holding_id, tx_id, date, dist_type, gross_amount, withholding_tax, net_amount, reinvested) "
                    "VALUES (?, ?, ?, 'dividend', ?, '0.00', ?, ?)",
                    (holding_id, tx_id, date, gross, net, reinvested),
                )
            set_version(cur, DISTRIBUTION_BACKFILL_KEY, 1)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ---------------------------------------------------------------
    # Tax-reporting support
    # ---------------------------------------------------------------

    def get_sheltered_activity(self, start_date: str, end_date: str) -> Dict[str, Decimal]:
        """What positions in SHELTERED brokerage accounts put on this
        module's shared ledger accounts between the two dates, as
        {ledger account name: amount} in that account's normal-balance sign
        (Revenue = credits - debits, Expense = debits - credits), so each
        figure is exactly the part of the account's own activity that
        belongs to sheltered positions.

        Why it exists: sheltered and taxable positions post to the SAME
        ledger accounts (a brokerage account's tax status can change and
        only ever affects reporting). A tax calculation that sums those
        accounts therefore includes sheltered gains and income unless this
        is subtracted. Deemed gains from a return of capital are included
        (they post to Realized Gains); only amounts that hit an income or
        expense account appear here, so the basis reduction of a return of
        capital never does."""
        activity: Dict[str, Decimal] = {}

        def add(account: str, amount: Decimal):
            if amount != ZERO:
                activity[account] = activity.get(account, ZERO) + amount

        for sale in self.get_realized_gains(start_date, end_date):
            if sale["tax_status"] != "sheltered":
                continue
            gain = sale["realized_gain"]
            if gain > ZERO:
                add(REALIZED_GAINS_ACCOUNT, gain)
            elif gain < ZERO:
                add(REALIZED_LOSSES_ACCOUNT, -gain)
        for d in self.get_distributions(start_date, end_date):
            if d["tax_status"] != "sheltered" or d["dist_type"] == RETURN_OF_CAPITAL:
                continue
            add(DISTRIBUTION_TYPES[d["dist_type"]][1], d["gross_amount"])
            add(WITHHOLDING_TAX_ACCOUNT, d["withholding_tax"])
        return activity

    # ---------------------------------------------------------------
    # Superficial losses (Canada) -- the arithmetic lives in superficial_loss.py
    # ---------------------------------------------------------------

    def _log_acquisition(self, cur, holding_id: Optional[int], tx_id: Optional[int], date: str,
                         quantity: Decimal, kind: str, note: Optional[str] = None):
        cur.execute(
            "INSERT INTO sql_investment_acquisitions (holding_id, tx_id, date, quantity, kind, note) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (holding_id, tx_id, date, str(quantity), kind, note),
        )

    def record_affiliated_acquisition(self, symbol: str, date: str, quantity: Decimal,
                                      note: str = "") -> Tuple[bool, str]:
        """Units of `symbol` bought by an AFFILIATED person -- your spouse or
        common-law partner, a corporation you control -- on `date`. The rule
        counts their purchases as yours, but this app can't see their
        accounts, so you tell it here. No ledger entry is made and no
        position changes; the only effect is on superficial-loss detection.
        A denied loss caused by such a purchase is permanent for you (it
        belongs on the affiliated person's cost base instead)."""
        symbol = (symbol or "").strip().upper()
        if not symbol:
            return False, "Symbol is required."
        if quantity <= ZERO:
            return False, "Quantity must be positive."
        try:
            _date.fromisoformat(date)
        except ValueError:
            return False, f"'{date}' isn't a valid date (use YYYY-MM-DD)."
        conn, cur = self.gl._connect()
        try:
            self._log_acquisition(cur, None, None, date, quantity, "affiliated", f"{symbol}|{note.strip()}")
            conn.commit()
        except Exception as e:
            conn.rollback()
            return False, str(e)
        finally:
            conn.close()
        return True, f"Recorded {quantity} {symbol} acquired by an affiliated person on {date}."

    def list_affiliated_acquisitions(self) -> List[dict]:
        conn, cur = self.gl._connect()
        try:
            cur.execute("SELECT id, date, quantity, note FROM sql_investment_acquisitions "
                        "WHERE kind = 'affiliated' ORDER BY date, id")
            out = []
            for row_id, date, quantity, note in cur.fetchall():
                symbol, _, text = (note or "").partition("|")
                out.append({"id": row_id, "symbol": symbol, "date": date, "quantity": Decimal(quantity), "note": text})
            return out
        finally:
            conn.close()

    def delete_affiliated_acquisition(self, acquisition_id: int) -> Tuple[bool, str]:
        conn, cur = self.gl._connect()
        try:
            cur.execute("DELETE FROM sql_investment_acquisitions WHERE id = ? AND kind = 'affiliated'", (acquisition_id,))
            removed = cur.rowcount
            conn.commit()
        finally:
            conn.close()
        return (True, "Removed.") if removed else (False, "No such affiliated purchase.")

    def analyze_superficial_losses(self, start_date: Optional[str] = None,
                                   end_date: Optional[str] = None) -> List[dict]:
        """Every loss sale in a TAXABLE position that the superficial loss rule
        denies in whole or part, oldest first. Derived from the recorded
        history each time, so it always reflects the data as it stands
        (including undo) and can never go stale.

        Per sale: `sold`/`acquired`/`held_at_end` (S, P, B of the rule, all in
        units as of the end of the 61-day period), `denied`, and where that
        denial lands -- `deferrable` (units now held in other TAXABLE
        positions: added to their cost base via apply_superficial_loss) vs
        `permanent` (held in a sheltered account or by an affiliated person:
        gone for good). `applied` is what has already been added to cost
        bases; `pending` is what is still to add. `targets` lists the
        positions involved. `reliable` is False, with `review_reasons`, when
        the recorded purchases and sales for the symbol don't add up to the
        units actually held (older history is incomplete): the figures are
        then a best estimate. Only SALE dates in the range are reported, but
        history on either side is used."""
        conn, cur = self.gl._connect()
        try:
            cur.execute(
                "SELECT h.id, h.symbol, h.account_name, a.name, a.tax_status FROM sql_investment_holdings h "
                "JOIN sql_investment_accounts a ON h.investment_account_id = a.id"
            )
            holdings = {r[0]: {"symbol": r[1], "account_name": r[2], "investment_account": r[3], "tax_status": r[4]}
                        for r in cur.fetchall()}
            cur.execute("SELECT id, holding_id, date, quantity, realized_gain FROM sql_investment_realized WHERE kind = 'sale'")
            sales = [{"id": r[0], "holding_id": r[1], "date": r[2], "quantity": Decimal(r[3]), "gain": Decimal(r[4])}
                     for r in cur.fetchall()]
            cur.execute("SELECT holding_id, date, quantity, note FROM sql_investment_acquisitions")
            acquisitions = [{"holding_id": r[0], "date": r[1], "quantity": Decimal(r[2]),
                             "symbol": (r[3] or "").partition("|")[0] if r[0] is None else holdings.get(r[0], {}).get("symbol")}
                            for r in cur.fetchall()]
            cur.execute("SELECT holding_id, date, numerator, denominator FROM sql_investment_corporate_actions "
                        "WHERE action = 'split' AND undone = 0")
            splits_by_holding: Dict[int, List[Tuple[str, Decimal]]] = {}
            for hid, date, num, den in cur.fetchall():
                splits_by_holding.setdefault(hid, []).append((date, Decimal(num) / Decimal(den)))
            cur.execute("SELECT holding_id, quantity FROM sql_investment_lots")
            open_qty: Dict[int, Decimal] = {}
            for hid, qty in cur.fetchall():
                open_qty[hid] = open_qty.get(hid, ZERO) + Decimal(qty)
            cur.execute("SELECT realized_id, target_holding_id, amount FROM sql_investment_superficial_applied")
            applied: Dict[Tuple[int, int], Decimal] = {}
            for realized_id, target_id, amount in cur.fetchall():
                applied[(realized_id, target_id)] = applied.get((realized_id, target_id), ZERO) + Decimal(amount)
        finally:
            conn.close()

        FAR = "9999-12-31"
        symbols_of = {}
        for hid, info in holdings.items():
            symbols_of.setdefault(info["symbol"], []).append(hid)
        symbol_splits: Dict[str, List[Tuple[str, Decimal]]] = {}
        for hid, lst in splits_by_holding.items():
            if hid in holdings:
                known = {d for d, _ in symbol_splits.setdefault(holdings[hid]["symbol"], [])}
                symbol_splits[holdings[hid]["symbol"]].extend(x for x in lst if x[0] not in known)

        def splits_for(holding_id: Optional[int], symbol: str):
            return splits_by_holding.get(holding_id, []) if holding_id is not None else symbol_splits.get(symbol, [])

        def held_at(holding_id: int, symbol: str, when: str) -> Decimal:
            total = ZERO
            for a in acquisitions:
                if a["holding_id"] == holding_id and a["date"] <= when:
                    total += a["quantity"] * sl_rules.split_factor(splits_for(holding_id, symbol), a["date"], when)
            for sale in sales:
                if sale["holding_id"] == holding_id and sale["date"] <= when:
                    total -= sale["quantity"] * sl_rules.split_factor(splits_for(holding_id, symbol), sale["date"], when)
            return total

        reasons_by_symbol: Dict[str, List[str]] = {}
        for symbol, hids in symbols_of.items():
            for hid in hids:
                expected = held_at(hid, symbol, FAR)
                actual = open_qty.get(hid, ZERO)
                if abs(expected - actual) > Decimal("0.000001"):
                    reasons_by_symbol.setdefault(symbol, []).append(
                        f"Recorded purchases and sales of {symbol} in '{holdings[hid]['investment_account']}' "
                        f"({expected}) don't match the units held ({actual}); older history is incomplete."
                    )

        results: List[dict] = []
        for sale in sorted(sales, key=lambda x: (x["date"], x["id"])):
            info = holdings.get(sale["holding_id"])
            if info is None or info["tax_status"] != "taxable" or sale["gain"] >= ZERO:
                continue
            if (start_date and sale["date"] < start_date) or (end_date and sale["date"] > end_date):
                continue
            symbol, sale_date = info["symbol"], sale["date"]
            window_start, window_end = sl_rules.window(sale_date)
            loss = -sale["gain"]
            sold = sale["quantity"] * sl_rules.split_factor(splits_by_holding.get(sale["holding_id"], []),
                                                            sale_date, window_end)
            acquired = ZERO
            acquired_by_holding: Dict[int, Decimal] = {}
            affiliated_acquired = ZERO
            affiliated_held = ZERO
            for a in acquisitions:
                if a["symbol"] != symbol:
                    continue
                units = a["quantity"] * sl_rules.split_factor(splits_for(a["holding_id"], symbol), a["date"], window_end)
                in_window = window_start <= a["date"] <= window_end
                if a["holding_id"] is None:
                    if a["date"] <= window_end:
                        affiliated_held += units
                    if in_window:
                        acquired += units
                        affiliated_acquired += units
                elif in_window:
                    acquired += units
                    acquired_by_holding[a["holding_id"]] = acquired_by_holding.get(a["holding_id"], ZERO) + units
            held_by_holding = {hid: max(held_at(hid, symbol, window_end), ZERO) for hid in symbols_of.get(symbol, [])}
            held_at_end = sum(held_by_holding.values(), ZERO) + affiliated_held

            denied = sl_rules.denied_amount(loss, sold, acquired, held_at_end)
            if denied <= ZERO:
                continue

            weights: Dict[Any, Decimal] = {}
            for hid, units in acquired_by_holding.items():
                weights[("holding", hid)] = min(units, held_by_holding.get(hid, ZERO))
            if affiliated_acquired > ZERO:
                weights[("affiliated", None)] = min(affiliated_acquired, affiliated_held)
            if sum((w for w in weights.values() if w > ZERO), ZERO) <= ZERO:
                # Everything bought in the window is gone again; the loss follows the identical
                # units still held at the end of the period instead.
                weights = {("holding", hid): units for hid, units in held_by_holding.items()}
                if affiliated_held > ZERO:
                    weights[("affiliated", None)] = affiliated_held
            allocation = sl_rules.allocate(denied, weights) or {("unallocated", None): denied}

            targets: List[dict] = []
            deferrable = permanent = applied_total = pending = ZERO
            over_applied = False
            for (kind, hid), amount in sorted(allocation.items(), key=lambda kv: (kv[0][0], kv[0][1] or 0)):
                target_info = holdings.get(hid) if kind == "holding" else None
                is_taxable = bool(target_info and target_info["tax_status"] == "taxable")
                done = applied.get((sale["id"], hid), ZERO) if kind == "holding" else ZERO
                targets.append({
                    "kind": kind, "holding_id": hid, "amount": amount, "applied": done,
                    "pending": max(amount - done, ZERO) if is_taxable else ZERO,
                    "taxable": is_taxable,
                    "investment_account": target_info["investment_account"] if target_info else None,
                })
                if is_taxable:
                    deferrable += amount
                    applied_total += done
                    pending += max(amount - done, ZERO)
                    over_applied = over_applied or done > amount
                else:
                    permanent += amount
            for (rid, hid), done in applied.items():          # applied to a position that is no longer a target
                if rid == sale["id"] and not any(t["holding_id"] == hid for t in targets):
                    applied_total += done
                    over_applied = True

            reasons = list(reasons_by_symbol.get(symbol, []))
            status = ("review" if over_applied else "pending" if pending > ZERO
                      else "permanent" if deferrable == ZERO else "applied")
            results.append({
                "realized_id": sale["id"], "symbol": symbol, "holding_id": sale["holding_id"],
                "investment_account": info["investment_account"], "sale_date": sale_date,
                "quantity": sale["quantity"], "loss": loss,
                "sold": sold, "acquired": acquired, "held_at_end": held_at_end,
                "window_start": window_start, "window_end": window_end,
                "denied": denied, "deferrable": deferrable, "permanent": permanent,
                "applied": applied_total, "pending": pending, "status": status,
                "targets": targets, "reliable": not reasons, "review_reasons": reasons,
            })
        return results

    def apply_superficial_loss(self, realized_id: int, force: bool = False) -> Tuple[bool, str]:
        """Add the still-pending part of a sale's denied loss to the cost base
        of the replacement units in your other TAXABLE positions.

        For each such position the ledger gets Dr its asset account / Cr Realized
        Losses, dated on the SALE (so the loss comes out of the same tax year it
        was recorded in), and the lots it was bought as are raised by the
        amount (an average-cost position's pool, by the same total). Each
        position's change is its own undoable action. The part that landed on
        a sheltered account or an affiliated person's purchase is never
        applied: it is permanently denied. Refuses when the recorded history
        doesn't reconcile unless `force` is true."""
        rows = [r for r in self.analyze_superficial_losses() if r["realized_id"] == realized_id]
        if not rows:
            return False, "That sale isn't a superficial loss (or no longer is)."
        analysis = rows[0]
        if analysis["status"] == "review":
            return False, ("More has been added to cost bases than this loss now allows. Review the "
                           "adjustments and undo the surplus before applying anything else.")
        if analysis["pending"] <= ZERO:
            return False, ("Nothing left to add to a cost base: "
                           + ("the denied loss is permanent (sheltered account or affiliated person)."
                              if analysis["deferrable"] == ZERO else "it has all been applied."))
        if not analysis["reliable"] and not force:
            return False, "The recorded history for this symbol is incomplete: " + " ".join(analysis["review_reasons"])

        messages: List[str] = []
        for target in analysis["targets"]:
            if not target["taxable"] or target["pending"] <= ZERO:
                continue
            ok, msg = self._apply_superficial_to_position(analysis, target["holding_id"], target["pending"])
            if not ok:
                done = "; ".join(messages)
                return False, (f"{msg}" + (f" (already applied: {done})" if done else ""))
            messages.append(msg)
        return True, " ".join(messages)

    def _apply_superficial_to_position(self, analysis: dict, holding_id: int, amount: Decimal) -> Tuple[bool, str]:
        holding = self.get_holding_by_id(holding_id)
        if holding is None:
            return False, "The replacement position no longer exists."
        sale_date = analysis["sale_date"]
        label = self._label(holding)

        conn, cur = self.gl._connect()
        try:
            lots = self._open_lots(cur, holding_id)
        finally:
            conn.close()
        window_lots = [l for l in lots if l.quantity > ZERO and analysis["window_start"] <= l.date_acquired <= analysis["window_end"]]
        chosen = window_lots or [l for l in lots if l.quantity > ZERO]
        if not chosen:
            return False, f"'{label}' has no units to add the loss to."
        shares = sl_rules.allocate(amount, {l.id: l.quantity for l in chosen})
        quantity_by_id = {l.id: l.quantity for l in chosen}

        desc = f"Superficial loss added to cost base: {label} (loss sold {sale_date})"
        ok, msg = self.gl.record_transaction(sale_date, desc, [
            (holding.account_name, amount, ZERO), (REALIZED_LOSSES_ACCOUNT, ZERO, amount),
        ])
        if not ok:
            return False, msg
        tx = self.gl.get_last_transaction()

        conn, cur = self.gl._connect()
        try:
            self._log_undo_snapshot(cur, holding_id, tx.id if tx else None, "sloss", lots)
            for lot in chosen:
                extra = shares.get(lot.id, ZERO)
                if extra:
                    cur.execute("UPDATE sql_investment_lots SET cost_basis_per_unit = ? WHERE id = ?",
                                (str(lot.cost_basis_per_unit + extra / quantity_by_id[lot.id]), int(lot.id)))
            cur.execute(
                "INSERT INTO sql_investment_superficial_applied (realized_id, target_holding_id, tx_id, amount, applied_on) "
                "VALUES (?, ?, ?, ?, ?)",
                (analysis["realized_id"], holding_id, tx.id if tx else 0, str(amount), _date.today().isoformat()),
            )
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"InvestmentEngine: ledger posted a superficial-loss adjustment for '{label}' but the lot update failed: {e}")
            return False, (f"The ledger entry was posted but updating cost basis failed ({e}). "
                           f"Check this holding's lots manually.")
        finally:
            conn.close()
        return True, f"Added {amount} to the cost base of {label}."

    def get_superficial_exclusions(self, start_date: str, end_date: str) -> Dict[str, Decimal]:
        """Denied-but-not-yet-reversed superficial losses for sales in the
        period, as {Realized Losses account: amount} -- the part of that
        ledger account's activity that is not a claimable capital loss.
        Applying a loss (which reverses it in the ledger) reduces this by the
        same amount, so the two never double count. A denied loss that is
        permanent stays here for good."""
        total = sum((r["denied"] - r["applied"] for r in self.analyze_superficial_losses(start_date, end_date)), ZERO)
        return {REALIZED_LOSSES_ACCOUNT: total} if total != ZERO else {}

    def get_tax_exclusions(self, start_date: str, end_date: str) -> Dict[str, Decimal]:
        """Everything this module has posted to its shared ledger accounts that
        a tax calculation must leave out: sheltered-account activity plus
        denied superficial losses. {ledger account: amount} in each
        account's normal-balance sign; subtract from the buckets those
        accounts are mapped to."""
        merged = dict(self.get_sheltered_activity(start_date, end_date))
        for account, amount in self.get_superficial_exclusions(start_date, end_date).items():
            merged[account] = merged.get(account, ZERO) + amount
        return {a: v for a, v in merged.items() if v != ZERO}
