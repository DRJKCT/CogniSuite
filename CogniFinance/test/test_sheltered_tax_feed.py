# test_sheltered_tax_feed.py
# Tests that sheltered-account (TFSA/RRSP-style) investment activity is kept
# out of tax buckets: InvestmentEngine.get_sheltered_activity(),
# investment_tax_feed.exclude_sheltered(), and the tax tab's seam.
#
# The key test runs the REAL GeneralLedger.aggregate_by_category over a fake
# ledger holding the same transactions, then checks the corrected bucket
# equals what the taxable-only engine reports -- so the arithmetic is tested
# against the ledger's own account/sign rules, not a copy of them.
#
#   python -m unittest test_sheltered_tax_feed -v

import ast
import os
import sys
import types
import unittest
from decimal import Decimal
from unittest import mock

from test_investment_multi_account import Base, scalar, FakeGL
import investment_tax_feed as feed
from investment_engine import (
    InvestmentEngine, DEFAULT_INVESTMENT_ACCOUNT, REALIZED_GAINS_ACCOUNT, REALIZED_LOSSES_ACCOUNT,
    DIVIDEND_INCOME_ACCOUNT, WITHHOLDING_TAX_ACCOUNT, DISTRIBUTION_TYPES,
)

D = Decimal
ELIGIBLE = DISTRIBUTION_TYPES["dividend_eligible"][1]
INTEREST = DISTRIBUTION_TYPES["interest"][1]


# ---------------------------------------------------------------------
# The ledger's own aggregate_by_category, run over the fake ledger's data
# ---------------------------------------------------------------------

def _real_aggregate_function():
    """GeneralLedger.aggregate_by_category: imported when the app is importable,
    otherwise lifted out of a ledger.py found next to the tests (or the sandbox
    upload folder). None -> the parity tests are skipped."""
    try:
        from ledger import GeneralLedger
        return GeneralLedger.aggregate_by_category
    except Exception:
        pass
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (os.path.join(here, "ledger.py"), "/mnt/user-data/uploads/ledger.py"):
        if os.path.exists(candidate):
            with open(candidate, encoding="utf-8") as f:
                source = f.read().replace("\r\n", "\n")
            for node in ast.walk(ast.parse(source)):
                if isinstance(node, ast.FunctionDef) and node.name == "aggregate_by_category":
                    segment = ast.get_source_segment(source, node)
                    import textwrap
                    namespace = {"ZERO": D("0"), "Dict": dict, "Any": object, "Decimal": D,
                                 "money": lambda v: D(v).quantize(D("0.01"))}
                    exec(textwrap.dedent(segment), namespace)
                    return namespace["aggregate_by_category"]
    return None


AGGREGATE = _real_aggregate_function()


class _AccountView:
    NORMAL_BALANCES = {"Asset": "DR", "Expense": "DR", "Liability": "CR", "Equity": "CR",
                       "Revenue": "CR", "Income": "CR"}

    def __init__(self, account_type):
        self.account_type = account_type


class _Line:
    def __init__(self, account_name, dr, cr):
        self.account_name, self.dr, self.cr = account_name, dr, cr


class _Tx:
    def __init__(self, date, lines):
        self.date, self.lines = date, lines


class LedgerView:
    """Just enough of GeneralLedger for aggregate_by_category, backed by FakeGL's tables."""

    def __init__(self, gl):
        self._gl = gl
        self.accounts = {name: _AccountView(acc.account_type) for name, acc in gl.accounts.items()}

    def get_transactions(self, start_date=None, end_date=None):
        conn, cur = self._gl._connect()
        cur.execute("SELECT id, date FROM sql_transactions ORDER BY id")
        txs = []
        for tx_id, date in cur.fetchall():
            if (start_date and date < start_date) or (end_date and date > end_date):
                continue
            cur.execute("SELECT account_name, dr, cr FROM sql_lines WHERE tx_id = ?", (tx_id,))
            txs.append(_Tx(date, [_Line(a, D(dr), D(cr)) for a, dr, cr in cur.fetchall()]))
        conn.close()
        return txs

    def aggregate(self, start, end, category_map):
        return AGGREGATE(self, start, end, category_map)


# ---------------------------------------------------------------------
# One realistic mix of taxable and sheltered activity
# ---------------------------------------------------------------------

class Scenario(Base):
    def setUp(self):
        super().setUp()
        self.eng = InvestmentEngine(self.gl)
        self.assertTrue(self.eng.add_investment_account("TFSA", "sheltered")[0])
        for symbol, acct in (("AAPL", None), ("AAPL", "TFSA"), ("KO", "TFSA")):
            name = self.eng.default_ledger_account_name(symbol, acct)
            ok, msg = self.eng.add_holding(symbol, name, "Investment — Equities", investment_account=acct)
            self.assertTrue(ok, msg)
        T, X = DEFAULT_INVESTMENT_ACCOUNT, "TFSA"
        e = self.eng
        buy = lambda s, d, q, p, a: self.assertTrue(e.buy(s, d, D(q), D(p), "Cash", investment_account=a)[0])
        sell = lambda s, d, q, p, a: self.assertTrue(e.sell(s, d, D(q), D(p), "Cash", investment_account=a)[0])
        buy("AAPL", "2024-01-10", "10", "100", T)
        buy("AAPL", "2024-01-10", "10", "100", X)
        buy("KO", "2024-01-10", "10", "1", X)
        e.record_distribution("AAPL", "2024-03-01", D("30"), "Cash", dist_type="dividend_eligible", investment_account=T)
        e.record_distribution("AAPL", "2024-03-01", D("50"), "Cash", dist_type="dividend_eligible",
                              withholding_tax=D("7.5"), investment_account=X)
        e.record_distribution("AAPL", "2024-04-01", D("10"), "Cash", dist_type="interest", investment_account=X)
        e.record_dividend_reinvestment("AAPL", "2024-05-01", D("20"), D("0.1"), dist_type="interest",
                                       withholding_tax=D("2"), investment_account=X)
        sell("AAPL", "2024-06-01", "5", "120", T)      # taxable gain 100
        sell("AAPL", "2024-06-01", "4", "130", X)      # sheltered gain 120
        sell("AAPL", "2024-07-01", "2", "90", X)       # sheltered loss 20
        self.assertTrue(e.record_return_of_capital("KO", "2024-09-01", D("100"), "Cash", investment_account=X)[0])  # deemed gain 90
        sell("AAPL", "2025-02-01", "1", "150", X)      # sheltered gain 50, next year

    def expected_2024(self):
        return {REALIZED_GAINS_ACCOUNT: D("210.00"), REALIZED_LOSSES_ACCOUNT: D("20.00"), ELIGIBLE: D("50.00"),
                INTEREST: D("30.00"), WITHHOLDING_TAX_ACCOUNT: D("9.50")}


class EngineSheltedActivityTests(Scenario):
    def test_only_sheltered_positions_are_counted_per_ledger_account(self):
        self.assertEqual(self.eng.get_sheltered_activity("2024-01-01", "2024-12-31"), self.expected_2024())

    def test_the_period_decides_what_is_counted(self):
        both_years = self.eng.get_sheltered_activity("2024-01-01", "2025-12-31")
        self.assertEqual(both_years[REALIZED_GAINS_ACCOUNT], D("260.00"))
        only_2025 = self.eng.get_sheltered_activity("2025-01-01", "2025-12-31")
        self.assertEqual(only_2025, {REALIZED_GAINS_ACCOUNT: D("50.00")})
        self.assertEqual(self.eng.get_sheltered_activity("2023-01-01", "2023-12-31"), {})

    def test_a_return_of_capital_contributes_only_its_deemed_gain(self):
        activity = self.eng.get_sheltered_activity("2024-09-01", "2024-09-30")
        self.assertEqual(activity, {REALIZED_GAINS_ACCOUNT: D("90.00")})        # not the 10 of basis reduction

    def test_status_changes_move_activity_in_and_out(self):
        self.assertTrue(self.eng.set_investment_account_tax_status("TFSA", "taxable")[0])
        self.assertEqual(self.eng.get_sheltered_activity("2024-01-01", "2025-12-31"), {})
        self.assertTrue(self.eng.set_investment_account_tax_status("TFSA", "sheltered")[0])
        self.assertEqual(self.eng.get_sheltered_activity("2024-01-01", "2024-12-31"), self.expected_2024())

    def test_undone_activity_is_no_longer_counted(self):
        self.assertTrue(self.eng.void_last_transaction("AAPL", investment_account="TFSA")[0])   # the 2025 sale
        self.assertEqual(self.eng.get_sheltered_activity("2024-01-01", "2025-12-31")[REALIZED_GAINS_ACCOUNT],
                         D("210.00"))

    def test_nothing_sheltered_means_an_empty_report(self):
        import tempfile
        other_dir = tempfile.mkdtemp()
        self.addCleanup(__import__("shutil").rmtree, other_dir, ignore_errors=True)
        eng = InvestmentEngine(FakeGL(other_dir))
        self.assertEqual(eng.get_sheltered_activity("2024-01-01", "2024-12-31"), {})


@unittest.skipIf(AGGREGATE is None, "no ledger.py available for the parity tests")
class ParityWithTheLedgersOwnAggregationTests(Scenario):
    PERIOD = ("2024-01-01", "2024-12-31")
    CATEGORY_MAP = {
        "capital_gains": [REALIZED_GAINS_ACCOUNT, {"account": REALIZED_LOSSES_ACCOUNT, "sign": -1}],
        "eligible_dividends": [ELIGIBLE],
        "interest_income": [INTEREST],
        "foreign_tax_paid": [WITHHOLDING_TAX_ACCOUNT],
        "salary": ["Cash"],           # an unrelated bucket must come through untouched
    }

    def aggregates(self):
        return LedgerView(self.gl).aggregate(*self.PERIOD, self.CATEGORY_MAP)

    def taxable_only(self):
        sales = self.eng.get_realized_gains(*self.PERIOD, taxable_only=True)
        dists = self.eng.get_distributions(*self.PERIOD, taxable_only=True)
        by_type = lambda t: sum((d["gross_amount"] for d in dists if d["dist_type"] == t), D("0"))
        return {
            "capital_gains": sum((s["realized_gain"] for s in sales), D("0")),
            "eligible_dividends": by_type("dividend_eligible"),
            "interest_income": by_type("interest"),
            "foreign_tax_paid": sum((d["withholding_tax"] for d in dists), D("0")),
        }

    def test_the_ledger_total_includes_sheltered_activity_and_the_correction_removes_exactly_it(self):
        raw = self.aggregates()
        self.assertEqual(raw["capital_gains"], D("290.00"))          # 100 taxable + 210 gains - 20 loss sheltered
        adjusted, notes = feed.exclude_sheltered(self.gl_view(), raw, self.CATEGORY_MAP, *self.PERIOD)
        for bucket, expected in self.taxable_only().items():
            self.assertEqual(adjusted[bucket], expected, bucket)
        self.assertEqual(adjusted["capital_gains"], D("100.00"))
        self.assertEqual(adjusted["salary"], raw["salary"])           # untouched
        self.assertEqual(len(notes), 4)
        self.assertTrue(any("'capital_gains'" in n and "net 190.00" in n for n in notes), notes)

    def gl_view(self):
        return self.gl

    def test_the_input_is_not_modified(self):
        raw = self.aggregates()
        before = dict(raw)
        feed.exclude_sheltered(self.gl, raw, self.CATEGORY_MAP, *self.PERIOD)
        self.assertEqual(raw, before)

    def test_an_account_named_under_two_buckets_is_adjusted_where_the_ledger_counted_it(self):
        cmap = {"first": [ELIGIBLE], "second": [ELIGIBLE]}                # the ledger gives it to "second"
        raw = LedgerView(self.gl).aggregate(*self.PERIOD, cmap)
        self.assertEqual((raw["first"], raw["second"]), (D("0.00"), D("80.00")))
        adjusted, _ = feed.exclude_sheltered(self.gl, raw, cmap, *self.PERIOD)
        self.assertEqual((adjusted["first"], adjusted["second"]), (D("0.00"), D("30.00")))

    def test_buckets_that_do_not_use_investment_accounts_are_left_alone(self):
        cmap = {"salary": ["Cash"]}
        raw = LedgerView(self.gl).aggregate(*self.PERIOD, cmap)
        adjusted, notes = feed.exclude_sheltered(self.gl, raw, cmap, *self.PERIOD)
        self.assertEqual((adjusted, notes), (raw, []))


class SheltedRevenueAndFailureTests(Scenario):
    def test_revenue_only_for_the_reconciliation_check(self):
        # gains 210 + eligible 50 + interest 30; the loss and the withholding tax are expenses
        self.assertEqual(feed.sheltered_revenue(self.gl, "2024-01-01", "2024-12-31"), D("290.00"))

    def test_an_engine_failure_is_reported_not_swallowed(self):
        raw = {"capital_gains": D("290.00")}
        with mock.patch.object(feed, "sheltered_activity", side_effect=RuntimeError("boom")):
            adjusted, notes = feed.exclude_sheltered(self.gl, raw, {"capital_gains": [REALIZED_GAINS_ACCOUNT]},
                                                     "2024-01-01", "2024-12-31")
            self.assertEqual(adjusted, raw)
            self.assertEqual(len(notes), 1)
            self.assertIn("may be included", notes[0])
            self.assertIn("boom", notes[0])
            self.assertEqual(feed.sheltered_revenue(self.gl, "2024-01-01", "2024-12-31"), D("0"))

    def test_no_activity_means_no_notes(self):
        adjusted, notes = feed.exclude_sheltered(self.gl, {"x": D("5.00")}, {"x": [REALIZED_GAINS_ACCOUNT]},
                                                 "2023-01-01", "2023-12-31")
        self.assertEqual((adjusted, notes), ({"x": D("5.00")}, []))


class ModuleNeverUsedTests(Base):
    def test_a_ledger_that_never_used_investments_is_not_touched(self):
        before = set(self.gl.accounts)
        self.assertEqual(feed.sheltered_activity(self.gl, "2024-01-01", "2024-12-31"), {})
        self.assertEqual(feed.sheltered_revenue(self.gl, "2024-01-01", "2024-12-31"), D("0"))
        adjusted, notes = feed.exclude_sheltered(self.gl, {"x": D("1.00")}, {"x": ["Cash"]}, "2024-01-01", "2024-12-31")
        self.assertEqual((adjusted, notes), ({"x": D("1.00")}, []))
        self.assertEqual(set(self.gl.accounts), before)                       # no accounts were created
        self.assertIsNone(scalar(self.gl, "SELECT name FROM sqlite_master WHERE name = 'sql_investment_accounts'"))


# ---------------------------------------------------------------------
# The tax tab's seam
# ---------------------------------------------------------------------

def _import_tax_tab():
    """The real tax_tab (only leaf modules such as ledger/tax_format are stubbed,
    and only when they can't be imported). None if PyQt6 or the module is missing."""
    try:
        import PyQt6  # noqa: F401
    except ImportError:
        return None
    import tax_test_support
    tax_test_support.ensure_leaf_modules()
    try:
        import tax_tab
        return tax_tab
    except ImportError:
        return None


TAX_TAB = _import_tax_tab()


@unittest.skipIf(TAX_TAB is None, "tax_tab.py (and PyQt6) not available")
class TaxTabSeamTests(Scenario):
    def stub_tab(self):
        return types.SimpleNamespace(gl=self.gl)

    def call(self, aggregates, category_map):
        return TAX_TAB.TaxTab._exclude_sheltered(self.stub_tab(), aggregates, category_map, "2024-01-01", "2024-12-31")

    def test_the_feed_is_wired_in(self):
        self.assertIs(TAX_TAB.investment_tax_feed, feed)

    def test_sheltered_activity_comes_out_of_the_bucket(self):
        adjusted, notes = self.call({"gains": D("310.00")}, {"gains": [REALIZED_GAINS_ACCOUNT]})
        self.assertEqual(adjusted["gains"], D("100.00"))
        self.assertEqual(len(notes), 1)

    def test_an_empty_category_map_is_a_passthrough(self):
        raw = {}
        self.assertEqual(self.call(raw, {}), (raw, []))

    def test_without_the_feed_module_the_tab_behaves_as_before(self):
        with mock.patch.object(TAX_TAB, "investment_tax_feed", None):
            raw = {"gains": D("310.00")}
            self.assertEqual(self.call(raw, {"gains": [REALIZED_GAINS_ACCOUNT]}), (raw, []))


if __name__ == "__main__":
    unittest.main(verbosity=2)
