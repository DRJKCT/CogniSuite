# test_investment_multi_account.py
# Tests for Phase 0 (schema_migrations.py) and Step 1 (brokerage accounts /
# multi-account positions in investment_engine.py).
#
# Runs with the standard library only (unittest) -- no PyQt6, no
# sqlcipher. A small FakeGL stands in for the real GeneralLedger and
# implements only what the engine touches (connection factory, accounts,
# record_transaction, backup). Plain sqlite3 is used underneath, so the
# SQL under test (including the table rebuild) is real.
#
#   python -m unittest test_investment_multi_account -v

import glob
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from collections import namedtuple
from decimal import Decimal, ROUND_HALF_UP

try:
    import currency  # noqa: F401  (use the project's real module when available)
except ImportError:  # sandbox / CI without the app on the path
    import types
    currency = types.ModuleType("currency")
    currency.to_base = lambda amount, rate: (amount * rate).quantize(Decimal("0.01"))
    currency.parse_decimal = lambda v, name="value": Decimal(str(v))
    currency.normalize_currency = lambda c: str(c).strip().upper()
    sys.modules["currency"] = currency

import schema_migrations
from schema_migrations import Migration, MigrationError, run_migrations
import investment_engine
from investment_engine import (
    InvestmentEngine, AmbiguousHoldingError, DEFAULT_INVESTMENT_ACCOUNT,
    INVESTMENT_MIGRATIONS, SCHEMA_MODULE,
)

D = Decimal


# ---------------------------------------------------------------------
# Fake ledger
# ---------------------------------------------------------------------

_Acc = namedtuple("_Acc", "name account_type report_line currency")
_Fx = namedtuple("_Fx", "currency rate source")
_FxRate = namedtuple("_FxRate", "rate rate_date source inverted")
_Line = namedtuple("_Line", "account_name dr cr fx")
_Tx = namedtuple("_Tx", "id")


class FakeGL:
    base_currency = "CAD"
    _LINE_SELECT_SQL = "SELECT account_name, dr, cr FROM sql_lines WHERE tx_id = ?"

    def __init__(self, directory):
        self.db_path = os.path.join(directory, "ledger.db")
        self.backup_dir = os.path.join(directory, "backups")
        self.accounts = {}
        self.fail_backup = False
        self.valid_report_lines = None          # None = accept any; a set = validate like the real ledger
        self.fx_rates = {"USD": Decimal("1.35")}
        conn, cur = self._connect()
        cur.execute("CREATE TABLE sql_transactions (id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT, "
                    "description TEXT, reconciled INTEGER DEFAULT 0, is_voided INTEGER DEFAULT 0)")
        cur.execute("CREATE TABLE sql_lines (tx_id INTEGER, account_name TEXT, dr TEXT, cr TEXT)")
        conn.commit()
        conn.close()
        self.create_account("Cash", "Asset", "Cash")

    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        return conn, conn.cursor()

    def create_account(self, name, acc_type, report_line=None, currency=None):
        if name in self.accounts:
            return False, "Account already exists."
        if self.valid_report_lines is not None and report_line not in self.valid_report_lines:
            return False, f"Unknown report line '{report_line}'."
        self.accounts[name] = _Acc(name, acc_type, report_line, currency or self.base_currency)
        return True, f"Account '{name}' created."

    def get_fx_rate(self, from_currency, to_currency, on_date):
        """Like the real ledger: identity for the same currency, a rate from the
        table for <currency> -> base, and None when no rate is on file."""
        if from_currency == to_currency:
            return _FxRate(Decimal(1), on_date, "identity", False)
        if to_currency == self.base_currency and from_currency in self.fx_rates:
            return _FxRate(self.fx_rates[from_currency], on_date, "fake", False)
        return None

    def convert_to_base(self, account, native_amount, date, fx_rate=None, fx_rate_source=None):
        """(base_amount, fx) like the real ledger: explicit rate wins, else the table."""
        currency = self.accounts[account].currency
        rate = Decimal(str(fx_rate)) if fx_rate is not None else self.fx_rates[currency]
        base = (native_amount * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
        return base, _Fx(currency, rate, fx_rate_source or "fake")

    def record_transaction(self, date, description, lines):
        norm = []
        for ln in lines:
            acct, dr, cr = ln[0], ln[1], ln[2]
            fx = ln[3] if len(ln) > 3 else None
            if acct not in self.accounts:
                return False, f"Unknown account '{acct}'."
            norm.append((acct, D(dr), D(cr), fx))
        if sum(l[1] for l in norm) != sum(l[2] for l in norm):
            return False, "Transaction does not balance."
        conn, cur = self._connect()
        cur.execute("INSERT INTO sql_transactions (date, description) VALUES (?, ?)", (date, description))
        tx_id = cur.lastrowid
        for acct, dr, cr, _fx in norm:
            cur.execute("INSERT INTO sql_lines VALUES (?, ?, ?, ?)", (tx_id, acct, str(dr), str(cr)))
        conn.commit()
        conn.close()
        return True, "ok"

    def get_last_transaction(self):
        conn, cur = self._connect()
        cur.execute("SELECT MAX(id) FROM sql_transactions")
        row = cur.fetchone()
        conn.close()
        return _Tx(row[0]) if row and row[0] else None

    def _line_from_row(self, row):
        return _Line(row[0], D(row[1]), D(row[2]), None)

    def period_lock_violation(self, date, account_names):
        return None

    def create_encrypted_backup(self, path=None):
        if self.fail_backup:
            return False, "disk full"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        shutil.copyfile(self.db_path, path)
        return True, f"Encrypted backup created at {path}"

    def balance(self, account):
        conn, cur = self._connect()
        cur.execute("SELECT dr, cr FROM sql_lines WHERE account_name = ?", (account,))
        total = sum((D(dr) - D(cr) for dr, cr in cur.fetchall()), D("0"))
        conn.close()
        return total


# Schema as it was BEFORE the migration runner (v1), verbatim, so the
# migration is exercised against what real installs actually contain.
LEGACY_SCHEMA = [
    """CREATE TABLE sql_investment_holdings (
        id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT UNIQUE,
        account_name TEXT UNIQUE, cost_basis_method TEXT DEFAULT 'FIFO')""",
    """CREATE TABLE sql_investment_lots (
        id INTEGER PRIMARY KEY AUTOINCREMENT, holding_id INTEGER NOT NULL,
        date_acquired TEXT NOT NULL, quantity TEXT NOT NULL, cost_basis_per_unit TEXT NOT NULL,
        acquiring_tx_id INTEGER, FOREIGN KEY(holding_id) REFERENCES sql_investment_holdings(id))""",
    """CREATE TABLE sql_investment_realized (
        id INTEGER PRIMARY KEY AUTOINCREMENT, holding_id INTEGER NOT NULL, date TEXT NOT NULL,
        quantity TEXT NOT NULL, cost_basis TEXT NOT NULL, proceeds TEXT NOT NULL,
        realized_gain TEXT NOT NULL, disposing_tx_id INTEGER,
        FOREIGN KEY(holding_id) REFERENCES sql_investment_holdings(id))""",
    """CREATE TABLE sql_investment_tx_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT, holding_id INTEGER NOT NULL, tx_id INTEGER NOT NULL,
        action TEXT NOT NULL, lots_before TEXT NOT NULL, undone INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY(holding_id) REFERENCES sql_investment_holdings(id))""",
    """CREATE TABLE sql_investment_corporate_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT, holding_id INTEGER NOT NULL, date TEXT NOT NULL,
        action TEXT NOT NULL, numerator TEXT NOT NULL, denominator TEXT NOT NULL, log_id INTEGER,
        undone INTEGER NOT NULL DEFAULT 0,
        FOREIGN KEY(holding_id) REFERENCES sql_investment_holdings(id))""",
]


def table_info(gl, table):
    conn, cur = gl._connect()
    cur.execute(f"PRAGMA table_info({table})")
    rows = [(r[1], r[2], r[3], r[4], r[5]) for r in cur.fetchall()]  # name, type, notnull, default, pk
    conn.close()
    return rows


def scalar(gl, sql, params=()):
    conn, cur = gl._connect()
    cur.execute(sql, params)
    row = cur.fetchone()
    conn.close()
    return row[0] if row else None


def seed_legacy(gl):
    """Two holdings, with lots, a sale, an undo-log entry and a split --
    written with plain SQL, in the pre-migration shape."""
    conn, cur = gl._connect()
    for ddl in LEGACY_SCHEMA:
        cur.execute(ddl)
    cur.execute("INSERT INTO sql_investment_holdings (symbol, account_name, cost_basis_method) "
                "VALUES ('AAPL', 'Investment: AAPL', 'FIFO')")
    cur.execute("INSERT INTO sql_investment_holdings (symbol, account_name, cost_basis_method) "
                "VALUES ('MSFT', 'Investment: MSFT', 'SPECIFIC')")
    cur.execute("INSERT INTO sql_investment_lots (holding_id, date_acquired, quantity, cost_basis_per_unit, acquiring_tx_id) "
                "VALUES (1, '2024-01-10', '10', '100', 1)")
    cur.execute("INSERT INTO sql_investment_lots (holding_id, date_acquired, quantity, cost_basis_per_unit, acquiring_tx_id) "
                "VALUES (2, '2024-02-01', '5', '200', 2)")
    cur.execute("INSERT INTO sql_investment_realized (holding_id, date, quantity, cost_basis, proceeds, realized_gain, disposing_tx_id) "
                "VALUES (1, '2024-06-01', '2', '200.00', '260.00', '60.00', 3)")
    cur.execute("INSERT INTO sql_investment_tx_log (holding_id, tx_id, action, lots_before) "
                "VALUES (1, 3, 'sell', '[]')")
    cur.execute("INSERT INTO sql_investment_corporate_actions (holding_id, date, action, numerator, denominator, log_id) "
                "VALUES (1, '2024-05-01', 'split', '2', '1', 1)")
    conn.commit()
    conn.close()
    gl.create_account("Investment: AAPL", "Asset", "Investment — Equities")
    gl.create_account("Investment: MSFT", "Asset", "Investment — Equities")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.gl = FakeGL(self.tmp)
        # Keep backups inside the temp dir regardless of the project's config.
        self._orig_backup_dir = schema_migrations._backup_dir
        schema_migrations._backup_dir = lambda gl: gl.backup_dir
        self.addCleanup(setattr, schema_migrations, "_backup_dir", self._orig_backup_dir)

    def backups(self):
        return sorted(glob.glob(os.path.join(self.gl.backup_dir, "pre_migration_*.db")))


# ---------------------------------------------------------------------
# Phase 0: migration runner
# ---------------------------------------------------------------------

class MigrationRunnerTests(Base):
    def test_fresh_install_migrates_without_backup(self):
        InvestmentEngine(self.gl)
        self.assertEqual(self.backups(), [])
        conn, cur = self.gl._connect()
        self.assertEqual(schema_migrations.get_version(cur, SCHEMA_MODULE), INVESTMENT_MIGRATIONS[-1].version)
        conn.close()
        cols = [c[0] for c in table_info(self.gl, "sql_investment_holdings")]
        self.assertIn("investment_account_id", cols)
        self.assertEqual(scalar(self.gl, "SELECT name FROM sql_investment_accounts"), DEFAULT_INVESTMENT_ACCOUNT)

    def test_reinit_is_idempotent(self):
        InvestmentEngine(self.gl)
        InvestmentEngine(self.gl)
        self.assertEqual(scalar(self.gl, "SELECT COUNT(*) FROM sql_investment_accounts"), 1)
        self.assertEqual(self.backups(), [])

    def test_legacy_install_is_backed_up_then_migrated_with_data_intact(self):
        seed_legacy(self.gl)
        before_lots = scalar(self.gl, "SELECT COUNT(*) FROM sql_investment_lots")
        eng = InvestmentEngine(self.gl)

        self.assertEqual(len(self.backups()), 1)
        # The backup is the PRE-migration database: still the legacy shape.
        bk = sqlite3.connect(self.backups()[0])
        names = [r[1] for r in bk.execute("PRAGMA table_info(sql_investment_holdings)")]
        bk.close()
        self.assertNotIn("investment_account_id", names)

        holdings = {h.symbol: h for h in eng.list_holdings()}
        self.assertEqual(set(holdings), {"AAPL", "MSFT"})
        self.assertEqual(holdings["AAPL"].id, 1)  # ids preserved
        self.assertEqual(holdings["MSFT"].id, 2)
        self.assertTrue(all(h.investment_account == DEFAULT_INVESTMENT_ACCOUNT and h.tax_status == "taxable"
                            for h in holdings.values()))
        self.assertEqual(holdings["MSFT"].cost_basis_method, "SPECIFIC")
        # Child rows untouched and still joined to the right holding.
        self.assertEqual(scalar(self.gl, "SELECT COUNT(*) FROM sql_investment_lots"), before_lots)
        self.assertEqual(eng.get_quantity_held("AAPL"), D("10"))
        self.assertEqual(eng.get_quantity_held("MSFT"), D("5"))
        realized = eng.get_realized_gains()
        self.assertEqual([(r["symbol"], r["realized_gain"]) for r in realized], [("AAPL", D("60.00"))])
        self.assertEqual(eng.get_corporate_actions("AAPL")[0]["action"], "split")

    def test_child_table_foreign_keys_still_reference_holdings(self):
        seed_legacy(self.gl)
        InvestmentEngine(self.gl)
        for table in ("sql_investment_lots", "sql_investment_realized",
                      "sql_investment_tx_log", "sql_investment_corporate_actions"):
            ddl = scalar(self.gl, "SELECT sql FROM sqlite_master WHERE name = ?", (table,))
            self.assertIn("REFERENCES sql_investment_holdings", ddl, table)
        # And no stray temp table is left behind.
        self.assertIsNone(scalar(self.gl, "SELECT name FROM sqlite_master WHERE name = 'sql_investment_holdings_new'"))

    def test_fresh_and_migrated_schemas_are_identical(self):
        InvestmentEngine(self.gl)
        fresh = {t: table_info(self.gl, t) for t in (
            "sql_investment_holdings", "sql_investment_accounts", "sql_investment_lots",
            "sql_investment_realized_lots", "sql_investment_method_changes",
            "sql_investment_distributions")}
        other = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, other, ignore_errors=True)
        gl2 = FakeGL(other)
        gl2.backup_dir = os.path.join(other, "backups")
        seed_legacy(gl2)
        InvestmentEngine(gl2)
        for t, cols in fresh.items():
            self.assertEqual(table_info(gl2, t), cols, t)

    def test_new_autoincrement_continues_after_preserved_ids(self):
        seed_legacy(self.gl)
        eng = InvestmentEngine(self.gl)
        ok, _ = eng.add_holding("GOOG", "Investment: GOOG", "Investment — Equities")
        self.assertTrue(ok)
        self.assertEqual(eng.get_holding("GOOG").id, 3)

    def test_failed_migration_rolls_back_and_can_be_retried(self):
        seed_legacy(self.gl)

        def broken(conn, cur):
            INVESTMENT_MIGRATIONS[0].fn(conn, cur)   # do the real work...
            raise RuntimeError("boom")               # ...then fail after it

        eng_cls = InvestmentEngine.__new__(InvestmentEngine)
        eng_cls.gl = self.gl
        eng_cls._create_baseline_schema()
        with self.assertRaises(MigrationError) as ctx:
            run_migrations(self.gl, SCHEMA_MODULE, [Migration(2, "broken", broken)],
                           lambda cur: True)
        self.assertIn("pre_migration_", str(ctx.exception))   # tells the user where the backup is
        # Rolled back: legacy shape and data intact, no version recorded as applied.
        cols = [c[0] for c in table_info(self.gl, "sql_investment_holdings")]
        self.assertNotIn("investment_account_id", cols)
        self.assertIsNone(scalar(self.gl, "SELECT name FROM sqlite_master WHERE name = 'sql_investment_accounts'"))
        self.assertEqual(scalar(self.gl, "SELECT COUNT(*) FROM sql_investment_holdings"), 2)
        # Retry with the real migration succeeds.
        eng = InvestmentEngine(self.gl)
        self.assertEqual({h.symbol for h in eng.list_holdings()}, {"AAPL", "MSFT"})

    def test_backup_failure_blocks_migration(self):
        seed_legacy(self.gl)
        self.gl.fail_backup = True
        with self.assertRaises(MigrationError) as ctx:
            InvestmentEngine(self.gl)
        self.assertIn("Nothing was changed", str(ctx.exception))
        cols = [c[0] for c in table_info(self.gl, "sql_investment_holdings")]
        self.assertNotIn("investment_account_id", cols)
        # Once backups work again, the same install upgrades normally.
        self.gl.fail_backup = False
        InvestmentEngine(self.gl)
        self.assertEqual(len(self.backups()), 1)

    def test_old_backups_are_pruned_to_the_most_recent_few(self):
        os.makedirs(self.gl.backup_dir)
        for i in range(8):
            open(os.path.join(self.gl.backup_dir, f"pre_migration_investment_v2_2020010{i}_000000.db"), "w").close()
        bystander = os.path.join(self.gl.backup_dir, "ledger_storage_backup.db")
        open(bystander, "w").close()
        seed_legacy(self.gl)
        InvestmentEngine(self.gl)
        self.assertEqual(len(self.backups()), schema_migrations.BACKUPS_TO_KEEP)
        self.assertTrue(os.path.exists(bystander))   # the user's regular backup is never touched

    def test_migration_versions_must_be_consecutive(self):
        with self.assertRaises(MigrationError):
            run_migrations(self.gl, "x", [Migration(3, "gap", lambda c, k: None)], lambda cur: False)


# ---------------------------------------------------------------------
# Step 1: brokerage accounts / multi-account positions
# ---------------------------------------------------------------------

class MultiAccountTests(Base):
    def setUp(self):
        super().setUp()
        self.eng = InvestmentEngine(self.gl)
        ok, msg = self.eng.add_investment_account("TFSA", "sheltered")
        self.assertTrue(ok, msg)
        for sym, acct in (("AAPL", None), ("AAPL", "TFSA")):
            name = self.eng.default_ledger_account_name(sym, acct)
            ok, msg = self.eng.add_holding(sym, name, "Investment — Equities", investment_account=acct)
            self.assertTrue(ok, msg)

    # In these helpers acct=None means "the default brokerage account" (the
    # engine itself treats None as "not specified", which is ambiguous here).
    def buy(self, acct, qty="10", price="100", date="2024-01-10"):
        return self.eng.buy("AAPL", date, D(qty), D(price), "Cash",
                            investment_account=acct or DEFAULT_INVESTMENT_ACCOUNT)

    def sell(self, acct, qty, price, date="2024-06-01"):
        return self.eng.sell("AAPL", date, D(qty), D(price), "Cash",
                             investment_account=acct or DEFAULT_INVESTMENT_ACCOUNT)

    def test_same_symbol_in_two_accounts_and_naming(self):
        self.assertEqual(self.eng.default_ledger_account_name("aapl"), "Investment: AAPL")
        self.assertEqual(self.eng.default_ledger_account_name("aapl", "TFSA"), "Investment: AAPL (TFSA)")
        self.assertEqual(len(self.eng.list_holdings()), 2)
        self.assertEqual({h.investment_account for h in self.eng.list_holdings()}, {DEFAULT_INVESTMENT_ACCOUNT, "TFSA"})

    def test_ambiguous_lookup_raises_and_action_methods_return_clean_errors(self):
        with self.assertRaises(AmbiguousHoldingError) as ctx:
            self.eng.get_holding("AAPL")
        self.assertEqual(set(ctx.exception.accounts), {DEFAULT_INVESTMENT_ACCOUNT, "TFSA"})
        ok, msg = self.eng.buy("AAPL", "2024-01-10", D("1"), D("1"), "Cash")
        self.assertFalse(ok)
        self.assertIn("more than one account", msg)
        self.assertEqual(self.gl.balance("Investment: AAPL"), D("0"))   # nothing posted
        for call in (lambda: self.eng.sell("AAPL", "2024-01-10", D("1"), D("1"), "Cash"),
                     lambda: self.eng.record_dividend("AAPL", "2024-01-10", D("1"), "Cash"),
                     lambda: self.eng.record_dividend_reinvestment("AAPL", "2024-01-10", D("1"), D("1")),
                     lambda: self.eng.record_stock_split("AAPL", "2024-01-10", D("2"), D("1")),
                     lambda: self.eng.void_last_transaction("AAPL")):
            ok, msg = call()
            self.assertFalse(ok)
            self.assertIn("more than one account", msg)

    def test_unambiguous_symbol_needs_no_account(self):
        ok, _ = self.eng.add_holding("MSFT", "Investment: MSFT", "Investment — Equities")
        self.assertTrue(ok)
        ok, msg = self.eng.buy("MSFT", "2024-01-10", D("3"), D("50"), "Cash")
        self.assertTrue(ok, msg)
        self.assertEqual(self.eng.get_quantity_held("MSFT"), D("3"))

    def test_account_lookup_is_case_insensitive(self):
        self.assertEqual(self.eng.get_holding("aapl", "tfsa").investment_account, "TFSA")

    def test_lots_are_isolated_per_position(self):
        self.assertTrue(self.buy(None, "10", "100")[0])
        self.assertTrue(self.buy("TFSA", "4", "250")[0])
        self.assertEqual(self.eng.get_quantity_held("AAPL", DEFAULT_INVESTMENT_ACCOUNT), D("10"))
        self.assertEqual(self.eng.get_quantity_held("AAPL", "TFSA"), D("4"))
        self.assertEqual(self.gl.balance("Investment: AAPL"), D("1000.00"))
        self.assertEqual(self.gl.balance("Investment: AAPL (TFSA)"), D("1000.00"))
        # Can't sell more than the TFSA position holds, even though the other account has plenty.
        ok, msg = self.sell("TFSA", "6", "300")
        self.assertFalse(ok)
        self.assertEqual(self.eng.get_quantity_held("AAPL", "TFSA"), D("4"))

    def test_sell_in_one_account_leaves_the_other_alone(self):
        self.buy(None, "10", "100")
        self.buy("TFSA", "10", "100")
        ok, msg = self.sell("TFSA", "4", "150")
        self.assertTrue(ok, msg)
        self.assertEqual(self.eng.get_quantity_held("AAPL", "TFSA"), D("6"))
        self.assertEqual(self.eng.get_quantity_held("AAPL", DEFAULT_INVESTMENT_ACCOUNT), D("10"))

    def test_realized_gains_carry_account_and_taxable_only_filter(self):
        self.buy(None, "10", "100")
        self.buy("TFSA", "10", "100")
        self.sell(None, "2", "130")      # +60 taxable
        self.sell("TFSA", "2", "150")    # +100 sheltered
        everything = self.eng.get_realized_gains()
        self.assertEqual({(r["investment_account"], r["tax_status"]) for r in everything},
                         {(DEFAULT_INVESTMENT_ACCOUNT, "taxable"), ("TFSA", "sheltered")})
        taxable = self.eng.get_realized_gains(taxable_only=True)
        self.assertEqual([(r["investment_account"], r["realized_gain"]) for r in taxable],
                         [(DEFAULT_INVESTMENT_ACCOUNT, D("60.00"))])

    def test_changing_tax_status_changes_reporting_only(self):
        self.buy("TFSA", "10", "100")
        self.sell("TFSA", "2", "150")
        self.assertEqual(self.eng.get_realized_gains(taxable_only=True), [])
        ok, _ = self.eng.set_investment_account_tax_status("TFSA", "taxable")
        self.assertTrue(ok)
        self.assertEqual(len(self.eng.get_realized_gains(taxable_only=True)), 1)
        self.assertEqual(self.eng.get_quantity_held("AAPL", "TFSA"), D("8"))
        self.assertFalse(self.eng.set_investment_account_tax_status("TFSA", "bogus")[0])
        self.assertFalse(self.eng.set_investment_account_tax_status("Nope", "taxable")[0])

    def test_split_applies_to_one_position_only(self):
        self.buy(None, "10", "100")
        self.buy("TFSA", "10", "100")
        ok, msg = self.eng.record_stock_split("AAPL", "2024-03-01", D("2"), D("1"), investment_account="TFSA")
        self.assertTrue(ok, msg)
        self.assertEqual(self.eng.get_quantity_held("AAPL", "TFSA"), D("20"))
        self.assertEqual(self.eng.get_quantity_held("AAPL", DEFAULT_INVESTMENT_ACCOUNT), D("10"))
        self.assertEqual(len(self.eng.get_corporate_actions("AAPL", "TFSA")), 1)
        self.assertEqual(self.eng.get_corporate_actions("AAPL", DEFAULT_INVESTMENT_ACCOUNT), [])
        # The same split can still be recorded for the other account (not a "duplicate").
        ok, msg = self.eng.record_stock_split("AAPL", "2024-03-01", D("2"), D("1"),
                                              investment_account=DEFAULT_INVESTMENT_ACCOUNT)
        self.assertTrue(ok, msg)

    def test_undo_is_per_position(self):
        self.buy(None, "10", "100")
        self.buy("TFSA", "5", "100", date="2024-02-01")
        ok, msg = self.eng.void_last_transaction("AAPL", investment_account="TFSA")
        self.assertTrue(ok, msg)
        self.assertEqual(self.eng.get_quantity_held("AAPL", "TFSA"), D("0"))
        self.assertEqual(self.eng.get_quantity_held("AAPL", DEFAULT_INVESTMENT_ACCOUNT), D("10"))
        self.assertEqual(self.gl.balance("Investment: AAPL (TFSA)"), D("0.00"))

    def test_dividend_and_drip_per_position(self):
        self.buy("TFSA", "10", "100")
        self.assertTrue(self.eng.record_dividend("AAPL", "2024-03-01", D("12.50"), "Cash",
                                                 investment_account="TFSA")[0])
        ok, msg = self.eng.record_dividend_reinvestment("AAPL", "2024-03-02", D("10.00"), D("0.1"),
                                                        investment_account="TFSA")
        self.assertTrue(ok, msg)
        self.assertEqual(self.eng.get_quantity_held("AAPL", "TFSA"), D("10.1"))
        self.assertEqual(self.eng.get_quantity_held("AAPL", DEFAULT_INVESTMENT_ACCOUNT), D("0"))

    def test_descriptions_label_non_default_accounts_only(self):
        self.buy(None, "1", "10")
        self.buy("TFSA", "1", "10")
        conn, cur = self.gl._connect()
        cur.execute("SELECT description FROM sql_transactions ORDER BY id")
        descs = [r[0] for r in cur.fetchall()]
        conn.close()
        self.assertEqual(descs[0], "Buy 1 AAPL @ 10")           # default account: unchanged wording
        self.assertEqual(descs[1], "Buy 1 AAPL [TFSA] @ 10")

    def test_duplicate_position_and_bad_inputs_refused(self):
        ok, msg = self.eng.add_holding("AAPL", "Investment: AAPL again", "Investment — Equities")
        self.assertFalse(ok)
        self.assertIn("already exists", msg)
        self.assertNotIn("Investment: AAPL again", self.gl.accounts)   # no orphan ledger account left behind
        ok, msg = self.eng.add_holding("AAPL", "X", "Investment — Equities", investment_account="Nope")
        self.assertFalse(ok)
        self.assertIn("Unknown brokerage account", msg)
        self.assertFalse(self.eng.add_holding("", "Y", "Investment — Equities")[0])

    def test_brokerage_account_management(self):
        self.assertFalse(self.eng.add_investment_account("tfsa")[0])           # case-insensitive duplicate
        self.assertFalse(self.eng.add_investment_account("  ")[0])
        self.assertFalse(self.eng.add_investment_account("RRSP", "bogus")[0])
        self.assertTrue(self.eng.add_investment_account("RRSP", "sheltered")[0])
        ok, msg = self.eng.rename_investment_account("RRSP", "Retirement")
        self.assertTrue(ok, msg)
        self.assertIsNotNone(self.eng.get_investment_account("retirement"))
        self.assertFalse(self.eng.rename_investment_account("Retirement", "TFSA")[0])  # name taken
        self.assertEqual([a.name for a in self.eng.list_investment_accounts()],
                         [DEFAULT_INVESTMENT_ACCOUNT, "TFSA", "Retirement"])

    def test_renaming_the_default_account_keeps_defaults_working(self):
        self.assertTrue(self.eng.rename_investment_account(DEFAULT_INVESTMENT_ACCOUNT, "Taxable")[0])
        ok, msg = self.eng.add_holding("MSFT", "Investment: MSFT", "Investment — Equities")  # no account named
        self.assertTrue(ok, msg)
        self.assertEqual(self.eng.get_holding("MSFT").investment_account, "Taxable")

    def test_holdings_summary_reports_each_position(self):
        self.buy(None, "10", "100")
        self.buy("TFSA", "4", "250")
        rows = {r["investment_account"]: r for r in self.eng.get_holdings_summary()}
        self.assertEqual(rows[DEFAULT_INVESTMENT_ACCOUNT]["total_cost_basis"], D("1000.00"))
        self.assertEqual(rows["TFSA"]["quantity_held"], D("4"))
        self.assertEqual(rows["TFSA"]["tax_status"], "sheltered")


if __name__ == "__main__":
    unittest.main(verbosity=2)
