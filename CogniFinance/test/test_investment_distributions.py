# test_investment_distributions.py
# Tests for Step 5: distribution types, withholding tax, return of capital,
# distribution records/reporting, migration v5 and the legacy backfill.
# Reuses FakeGL / helpers from test_investment_multi_account.py.
#
#   python -m unittest test_investment_distributions -v

import csv
import os
import unittest
from decimal import Decimal

from test_investment_multi_account import Base, scalar
import schema_migrations
from investment_engine import (
    InvestmentEngine, DEFAULT_INVESTMENT_ACCOUNT, INVESTMENT_MIGRATIONS, SCHEMA_MODULE,
    DISTRIBUTION_TYPES, DISTRIBUTION_BACKFILL_KEY, DIVIDEND_INCOME_ACCOUNT, WITHHOLDING_TAX_ACCOUNT,
    REALIZED_GAINS_ACCOUNT,
)

D = Decimal
HOLDING = "Investment: AAPL"


class DistBase(Base):
    METHOD = "FIFO"

    def setUp(self):
        super().setUp()
        self.eng = InvestmentEngine(self.gl)
        ok, msg = self.eng.add_holding("AAPL", HOLDING, "Investment — Equities", cost_basis_method=self.METHOD)
        self.assertTrue(ok, msg)

    def buy(self, date, qty, price, symbol="AAPL", acct=None):
        ok, msg = self.eng.buy(symbol, date, D(qty), D(price), "Cash", investment_account=acct)
        self.assertTrue(ok, msg)

    def lots(self, symbol="AAPL", acct=None):
        return [(l.date_acquired, l.quantity, l.cost_basis_per_unit) for l in self.eng.get_open_lots(symbol, acct)]

    def tx_count(self):
        return scalar(self.gl, "SELECT COUNT(*) FROM sql_transactions")

    def dist_count(self):
        return scalar(self.gl, "SELECT COUNT(*) FROM sql_investment_distributions")

    def bal(self, account):
        return self.gl.balance(account)


class DistributionTypeTests(DistBase):
    def test_plain_dividend_is_unchanged(self):
        self.buy("2024-01-10", "10", "100")
        ok, msg = self.eng.record_dividend("AAPL", "2024-03-01", D("25"), "Cash")
        self.assertTrue(ok, msg)
        self.assertEqual(msg, "Dividend of 25 recorded for AAPL.")
        self.assertEqual(self.bal(DIVIDEND_INCOME_ACCOUNT), D("-25"))
        d = self.eng.get_distributions()[0]
        self.assertEqual((d["dist_type"], d["gross_amount"], d["withholding_tax"], d["net_amount"], d["reinvested"]),
                         ("dividend", D("25"), D("0"), D("25"), False))

    def test_each_type_posts_to_its_own_account_created_on_first_use(self):
        self.buy("2024-01-10", "10", "100")
        for dist_type, (label, account, line) in DISTRIBUTION_TYPES.items():
            if dist_type != "dividend":
                self.assertNotIn(account, self.gl.accounts, f"{account} should not exist yet")
        for n, dist_type in enumerate(DISTRIBUTION_TYPES, start=1):
            ok, msg = self.eng.record_distribution("AAPL", f"2024-0{n}-15", D(10 * n), "Cash", dist_type=dist_type)
            self.assertTrue(ok, f"{dist_type}: {msg}")
            label, account, line = DISTRIBUTION_TYPES[dist_type]
            self.assertEqual(self.gl.accounts[account].account_type, "Revenue")
            self.assertEqual(self.gl.accounts[account].report_line, line)
            self.assertEqual(self.bal(account), D(-10 * n))
            self.assertTrue(msg.startswith(label), msg)
        self.assertEqual({d["dist_type"] for d in self.eng.get_distributions()}, set(DISTRIBUTION_TYPES))

    def test_record_dividend_accepts_a_type_and_withholding(self):
        ok, msg = self.eng.record_dividend("AAPL", "2024-03-01", D("40"), "Cash", dist_type="interest",
                                           withholding_tax=D("4"))
        self.assertTrue(ok, msg)
        d = self.eng.get_distributions()[0]
        self.assertEqual((d["dist_type"], d["gross_amount"], d["withholding_tax"], d["net_amount"]),
                         ("interest", D("40"), D("4"), D("36")))

    def test_withholding_splits_cash_income_and_tax(self):
        ok, msg = self.eng.record_distribution("AAPL", "2024-03-01", D("100"), "Cash",
                                               dist_type="dividend_non_eligible", withholding_tax=D("15"))
        self.assertTrue(ok, msg)
        self.assertEqual(self.bal("Cash"), D("85"))                        # net reached the account
        self.assertEqual(self.bal("Non-Eligible Dividend Income — Investments"), D("-100"))   # income is gross
        self.assertEqual(self.bal(WITHHOLDING_TAX_ACCOUNT), D("15"))
        acct = self.gl.accounts[WITHHOLDING_TAX_ACCOUNT]
        self.assertEqual((acct.account_type, acct.report_line), ("Expense", "Income Tax Expense"))
        d = self.eng.get_distributions()[0]
        self.assertEqual((d["gross_amount"], d["withholding_tax"], d["net_amount"]), (D("100"), D("15"), D("85")))

    def test_no_withholding_account_is_created_when_nothing_was_withheld(self):
        self.eng.record_distribution("AAPL", "2024-03-01", D("100"), "Cash")
        self.assertNotIn(WITHHOLDING_TAX_ACCOUNT, self.gl.accounts)

    def test_bad_inputs_are_refused_and_post_nothing(self):
        before = self.tx_count()
        for kwargs in ({"withholding_tax": D("-1")}, {"withholding_tax": D("100")}, {"withholding_tax": D("120")},
                       {"dist_type": "bogus"}):
            ok, msg = self.eng.record_distribution("AAPL", "2024-03-01", D("100"), "Cash", **kwargs)
            self.assertFalse(ok, kwargs)
        ok, msg = self.eng.record_distribution("AAPL", "2024-03-01", D("0"), "Cash")
        self.assertFalse(ok)
        ok, msg = self.eng.record_distribution("AAPL", "2024-03-01", D("5"), "Cash", dist_type="return_of_capital")
        self.assertFalse(ok)
        self.assertIn("record_return_of_capital", msg)
        self.assertEqual(self.tx_count(), before)
        self.assertEqual(self.dist_count(), 0)

    def test_foreign_currency_withholding_balances_in_base(self):
        self.gl.create_account("Cash USD", "Asset", "Cash", currency="USD")
        ok, msg = self.eng.record_distribution("AAPL", "2024-03-01", D("100"), "Cash USD", withholding_tax=D("15"))
        self.assertTrue(ok, msg)                                            # FakeGL rejects unbalanced entries
        self.assertEqual(self.bal("Cash USD"), D("114.75"))                 # 85 USD @ 1.35
        self.assertEqual(self.bal(DIVIDEND_INCOME_ACCOUNT), D("-135.00"))   # 100 USD @ 1.35
        self.assertEqual(self.bal(WITHHOLDING_TAX_ACCOUNT), D("20.25"))
        d = self.eng.get_distributions()[0]
        self.assertEqual((d["gross_amount"], d["withholding_tax"], d["net_amount"]),
                         (D("135.00"), D("20.25"), D("114.75")))

    def test_awkward_foreign_rounding_still_balances_to_the_cent(self):
        self.gl.create_account("Cash USD", "Asset", "Cash", currency="USD")
        ok, msg = self.eng.record_distribution("AAPL", "2024-03-01", D("33.33"), "Cash USD",
                                               withholding_tax=D("4.99"), fx_rate=D("1.3517"))
        self.assertTrue(ok, msg)
        d = self.eng.get_distributions()[0]
        self.assertEqual(d["gross_amount"], d["withholding_tax"] + d["net_amount"])
        self.assertGreaterEqual(d["withholding_tax"], D("0"))
        self.assertEqual(d["net_amount"], (D("28.34") * D("1.3517")).quantize(D("0.01")))

    def test_missing_report_lines_give_a_clear_error_and_post_nothing(self):
        self.gl.valid_report_lines = {"Cash", "Investment — Equities", "Investment — Dividend Income",
                                      "Investment — Realized Gains", "Investment — Realized Losses",
                                      "Income Tax Expense"}
        before = self.tx_count()
        ok, msg = self.eng.record_distribution("AAPL", "2024-03-01", D("10"), "Cash", dist_type="interest")
        self.assertFalse(ok)
        self.assertIn("REPORT_LINE_METADATA", msg)
        self.assertEqual((self.tx_count(), self.dist_count()), (before, 0))
        # the generic dividend type still works with the lines the ledger already has
        self.assertTrue(self.eng.record_distribution("AAPL", "2024-03-01", D("10"), "Cash")[0])

    def test_undo_removes_the_record_and_reverses_the_ledger(self):
        self.eng.record_distribution("AAPL", "2024-03-01", D("100"), "Cash", dist_type="interest",
                                     withholding_tax=D("15"))
        self.assertEqual(self.dist_count(), 1)
        ok, msg = self.eng.void_last_transaction("AAPL")
        self.assertTrue(ok, msg)
        self.assertEqual(self.dist_count(), 0)
        for account in ("Cash", "Interest Income — Investments", WITHHOLDING_TAX_ACCOUNT):
            self.assertEqual(self.bal(account), D("0"), account)


class DistributionReportingTests(DistBase):
    def setUp(self):
        super().setUp()
        self.assertTrue(self.eng.add_investment_account("TFSA", "sheltered")[0])
        self.assertTrue(self.eng.add_holding("AAPL", "Investment: AAPL (TFSA)", "Investment — Equities",
                                             investment_account="TFSA")[0])
        self.buy("2024-01-10", "10", "100", acct=DEFAULT_INVESTMENT_ACCOUNT)
        self.buy("2024-01-10", "10", "100", acct="TFSA")
        rec = self.eng.record_distribution
        rec("AAPL", "2024-03-01", D("50"), "Cash", dist_type="dividend_eligible", investment_account=DEFAULT_INVESTMENT_ACCOUNT)
        rec("AAPL", "2024-06-01", D("20"), "Cash", dist_type="interest", withholding_tax=D("2"),
            investment_account=DEFAULT_INVESTMENT_ACCOUNT)
        rec("AAPL", "2025-03-01", D("30"), "Cash", dist_type="dividend_eligible", investment_account=DEFAULT_INVESTMENT_ACCOUNT)
        rec("AAPL", "2024-03-01", D("70"), "Cash", dist_type="dividend_eligible", investment_account="TFSA")

    def test_filters(self):
        self.assertEqual(len(self.eng.get_distributions()), 4)
        self.assertEqual(len(self.eng.get_distributions(taxable_only=True)), 3)
        self.assertEqual({d["investment_account"] for d in self.eng.get_distributions(taxable_only=True)},
                         {DEFAULT_INVESTMENT_ACCOUNT})
        in_2024 = self.eng.get_distributions("2024-01-01", "2024-12-31")
        self.assertEqual([d["date"] for d in in_2024], ["2024-03-01", "2024-03-01", "2024-06-01"])
        self.assertEqual(len(self.eng.get_distributions(dist_type="interest")), 1)

    def test_totals_by_type(self):
        totals = self.eng.get_distribution_totals("2024-01-01", "2024-12-31", taxable_only=True)
        self.assertEqual(set(totals), {"dividend_eligible", "interest"})
        self.assertEqual((totals["dividend_eligible"]["count"], totals["dividend_eligible"]["gross"]), (1, D("50")))
        self.assertEqual((totals["interest"]["gross"], totals["interest"]["withholding_tax"], totals["interest"]["net"]),
                         (D("20"), D("2"), D("18")))
        self.assertEqual(totals["interest"]["label"], "Interest")


class ReinvestedDistributionTests(DistBase):
    def test_default_reinvestment_behaves_as_before(self):
        self.buy("2024-01-10", "10", "100")
        ok, msg = self.eng.record_dividend_reinvestment("AAPL", "2024-03-01", D("60"), D("0.5"))
        self.assertTrue(ok, msg)
        self.assertEqual(msg, "Reinvested dividend of 60.00 into 0.5 AAPL.")
        self.assertEqual(self.lots()[-1], ("2024-03-01", D("0.5"), D("120")))
        self.assertEqual(self.bal(DIVIDEND_INCOME_ACCOUNT), D("-60.00"))

    def test_typed_reinvestment_with_withholding_uses_the_net_as_basis(self):
        self.buy("2024-01-10", "10", "100")
        ok, msg = self.eng.record_dividend_reinvestment("AAPL", "2024-03-01", D("60"), D("0.5"),
                                                        dist_type="dividend_eligible", withholding_tax=D("9"))
        self.assertTrue(ok, msg)
        self.assertEqual(self.lots()[-1], ("2024-03-01", D("0.5"), D("102")))          # 51 net / 0.5
        self.assertEqual(self.bal(HOLDING), D("1051.00"))
        self.assertEqual(self.bal("Eligible Dividend Income — Investments"), D("-60.00"))
        self.assertEqual(self.bal(WITHHOLDING_TAX_ACCOUNT), D("9.00"))
        d = self.eng.get_distributions()[0]
        self.assertEqual((d["dist_type"], d["gross_amount"], d["withholding_tax"], d["net_amount"], d["reinvested"]),
                         ("dividend_eligible", D("60.00"), D("9.00"), D("51.00"), True))
        ok, msg = self.eng.void_last_transaction("AAPL")
        self.assertTrue(ok, msg)
        self.assertEqual(self.lots(), [("2024-01-10", D("10"), D("100"))])
        self.assertEqual(self.dist_count(), 0)
        for account in (HOLDING, "Eligible Dividend Income — Investments", WITHHOLDING_TAX_ACCOUNT):
            self.assertEqual(self.bal(account), D("1000") if account == HOLDING else D("0"), account)

    def test_foreign_reinvestment_converts_gross_and_withholding(self):
        self.buy("2024-01-10", "10", "100")
        ok, msg = self.eng.record_dividend_reinvestment("AAPL", "2024-03-01", D("60"), D("0.5"), currency="USD",
                                                        fx_rate=D("1.35"), withholding_tax=D("9"))
        self.assertTrue(ok, msg)
        d = self.eng.get_distributions()[0]
        self.assertEqual((d["gross_amount"], d["withholding_tax"], d["net_amount"]),
                         (D("81.00"), D("12.15"), D("68.85")))
        self.assertEqual(self.lots()[-1][1], D("0.5"))
        self.assertEqual((self.lots()[-1][1] * self.lots()[-1][2]).quantize(D("0.01")), D("68.85"))

    def test_validation(self):
        self.buy("2024-01-10", "10", "100")
        before = self.tx_count()
        self.assertFalse(self.eng.record_dividend_reinvestment("AAPL", "2024-03-01", D("60"), D("0.5"),
                                                               withholding_tax=D("60"))[0])
        self.assertFalse(self.eng.record_dividend_reinvestment("AAPL", "2024-03-01", D("60"), D("0.5"),
                                                               dist_type="return_of_capital")[0])
        self.assertFalse(self.eng.record_dividend_reinvestment("AAPL", "2024-03-01", D("60"), D("0.5"),
                                                               dist_type="bogus")[0])
        self.assertEqual(self.tx_count(), before)


class ReinvestedAcbTests(DistBase):
    METHOD = "ACB"

    def test_reinvested_typed_distribution_joins_the_pool_at_net(self):
        self.buy("2024-01-10", "10", "100")
        self.assertTrue(self.eng.record_dividend_reinvestment("AAPL", "2024-03-01", D("60"), D("0.5"),
                                                              dist_type="interest", withholding_tax=D("9"))[0])
        (date, qty, cpu), = self.lots()
        self.assertEqual((date, qty), ("2024-03-01", D("10.5")))
        self.assertEqual((qty * cpu).quantize(D("0.01")), D("1051.00"))


class ReturnOfCapitalTests(DistBase):
    def roc(self, date, amount, **kw):
        return self.eng.record_return_of_capital("AAPL", date, D(amount), "Cash", **kw)

    def test_simple_roc_reduces_basis_per_unit(self):
        self.buy("2024-01-10", "10", "100")
        ok, msg = self.roc("2024-06-01", "50")
        self.assertTrue(ok, msg)
        self.assertEqual(msg, "Return of capital of 50 recorded for AAPL; cost basis reduced by 50.00.")
        self.assertEqual(self.lots(), [("2024-01-10", D("10"), D("95"))])
        self.assertEqual(self.bal(HOLDING), D("950.00"))
        self.assertEqual(self.bal("Cash"), D("-1000") + D("50"))
        d = self.eng.get_distributions()[0]
        self.assertEqual((d["dist_type"], d["label"], d["gross_amount"], d["basis_reduction"], d["excess_gain"]),
                         ("return_of_capital", "Return of capital", D("50"), D("50.00"), D("0.00")))
        self.assertEqual(self.eng.get_realized_gains(), [])                   # no gain, no realized row

    def test_every_lot_gets_the_same_per_unit_reduction(self):
        self.buy("2024-01-10", "10", "100")
        self.buy("2024-02-10", "5", "60")
        self.assertTrue(self.roc("2024-06-01", "30")[0])                      # 30 / 15 units = 2 per unit
        self.assertEqual(self.lots(), [("2024-01-10", D("10"), D("98")), ("2024-02-10", D("5"), D("58"))])
        self.assertEqual(self.bal(HOLDING), D("1270.00"))

    def test_only_lots_held_on_the_date_are_reduced(self):
        self.buy("2024-01-10", "10", "100")
        self.buy("2024-03-10", "10", "100")
        self.assertTrue(self.roc("2024-02-01", "20")[0])
        self.assertEqual(self.lots(), [("2024-01-10", D("10"), D("98")), ("2024-03-10", D("10"), D("100"))])

    def test_excess_over_basis_becomes_a_deemed_capital_gain(self):
        self.buy("2024-01-10", "10", "1")                                     # basis 10
        self.buy("2024-02-10", "10", "100")                                   # basis 1000
        ok, msg = self.roc("2024-06-01", "400")                               # 20 per unit
        self.assertTrue(ok, msg)
        self.assertIn("190.00 exceeded the remaining basis", msg)
        self.assertEqual(self.lots(), [("2024-01-10", D("10"), D("0")), ("2024-02-10", D("10"), D("80"))])
        self.assertEqual(self.bal(HOLDING), D("800.00"))                      # 10 + 1000 - 210
        self.assertEqual(self.bal(REALIZED_GAINS_ACCOUNT), D("-190.00"))
        self.assertEqual(self.bal("Cash"), D("-1010") + D("400"))
        d = self.eng.get_distributions()[0]
        self.assertEqual((d["basis_reduction"], d["excess_gain"]), (D("210.00"), D("190.00")))
        sale = self.eng.get_realized_gains()[0]
        self.assertEqual((sale["kind"], sale["quantity"], sale["proceeds"], sale["cost_basis"], sale["realized_gain"],
                          sale["date"], sale["lot_count"]),
                         ("roc_excess", D("0"), D("190.00"), D("0.00"), D("190.00"), "2024-06-01", 0))

    def test_acb_pool_and_a_second_return_after_basis_hits_zero(self):
        ok, _ = self.eng.add_holding("MSFT", "Investment: MSFT", "Investment — Equities", cost_basis_method="ACB")
        self.assertTrue(ok)
        self.buy("2024-01-10", "10", "40", symbol="MSFT")
        self.buy("2024-02-10", "10", "60", symbol="MSFT")                     # pool 20 @ 50
        ok, msg = self.eng.record_return_of_capital("MSFT", "2024-06-01", D("1500"), "Cash")
        self.assertTrue(ok, msg)
        self.assertEqual([(q, c) for _d, q, c in self.lots("MSFT")], [(D("20"), D("0"))])
        d = self.eng.get_distributions()[0]
        self.assertEqual((d["basis_reduction"], d["excess_gain"]), (D("1000.00"), D("500.00")))
        ok, msg = self.eng.record_return_of_capital("MSFT", "2024-07-01", D("100"), "Cash")   # basis already zero
        self.assertTrue(ok, msg)
        d2 = self.eng.get_distributions()[1]
        self.assertEqual((d2["basis_reduction"], d2["excess_gain"]), (D("0.00"), D("100.00")))
        self.assertEqual(self.bal("Investment: MSFT"), D("0.00"))
        self.assertEqual(self.bal(REALIZED_GAINS_ACCOUNT), D("-600.00"))

    def test_undo_restores_lots_and_removes_the_deemed_gain(self):
        self.buy("2024-01-10", "10", "1")
        self.buy("2024-02-10", "10", "100")
        before = scalar(self.gl, "SELECT COUNT(*) FROM sql_investment_lots")
        acq_before = scalar(self.gl, "SELECT GROUP_CONCAT(acquiring_tx_id) FROM sql_investment_lots")
        self.assertTrue(self.roc("2024-06-01", "400")[0])
        ok, msg = self.eng.void_last_transaction("AAPL")
        self.assertTrue(ok, msg)
        self.assertEqual(self.lots(), [("2024-01-10", D("10"), D("1")), ("2024-02-10", D("10"), D("100"))])
        self.assertEqual(scalar(self.gl, "SELECT COUNT(*) FROM sql_investment_lots"), before)
        self.assertEqual(scalar(self.gl, "SELECT GROUP_CONCAT(acquiring_tx_id) FROM sql_investment_lots"), acq_before)
        self.assertEqual(self.eng.get_realized_gains(), [])
        self.assertEqual(self.dist_count(), 0)
        self.assertEqual(self.bal(REALIZED_GAINS_ACCOUNT), D("0"))
        self.assertEqual(self.bal(HOLDING), D("1010.00"))

    def test_refused_when_a_later_sale_is_already_recorded(self):
        self.buy("2024-01-10", "10", "100")
        self.assertTrue(self.eng.sell("AAPL", "2024-07-01", D("2"), D("120"), "Cash")[0])
        before = (self.tx_count(), self.lots())
        ok, msg = self.roc("2024-06-01", "50")
        self.assertFalse(ok)
        self.assertIn("already recorded", msg)
        self.assertEqual((self.tx_count(), self.lots()), before)
        self.assertTrue(self.roc("2024-08-01", "50")[0])                       # after the sale: fine

    def test_refusals(self):
        self.assertFalse(self.roc("2024-06-01", "50")[0])                      # nothing held at all
        self.buy("2024-03-10", "10", "100")
        ok, msg = self.roc("2024-02-01", "50")
        self.assertFalse(ok)
        self.assertIn("held on 2024-02-01", msg)
        self.assertFalse(self.roc("2024-06-01", "0")[0])
        self.assertEqual(self.lots(), [("2024-03-10", D("10"), D("100"))])
        self.assertEqual(self.dist_count(), 0)

    def test_acb_refuses_when_the_pool_includes_later_purchases(self):
        ok, _ = self.eng.add_holding("MSFT", "Investment: MSFT", "Investment — Equities", cost_basis_method="ACB")
        self.assertTrue(ok)
        self.buy("2024-01-10", "10", "40", symbol="MSFT")
        self.buy("2024-03-10", "10", "60", symbol="MSFT")
        before = self.lots("MSFT")
        ok, msg = self.eng.record_return_of_capital("MSFT", "2024-02-01", D("100"), "Cash")
        self.assertFalse(ok)
        self.assertIn("ACB", msg)
        self.assertEqual(self.lots("MSFT"), before)

    def test_foreign_currency(self):
        self.gl.create_account("Cash USD", "Asset", "Cash", currency="USD")
        self.buy("2024-01-10", "10", "100")
        ok, msg = self.eng.record_return_of_capital("AAPL", "2024-06-01", D("100"), "Cash USD", fx_rate=D("1.35"))
        self.assertTrue(ok, msg)
        self.assertEqual(self.bal("Cash USD"), D("135.00"))
        self.assertEqual(self.lots()[0][2], D("86.5"))                         # 100 - 135/10
        self.assertEqual(self.bal(HOLDING), D("865.00"))

    def test_sheltered_positions_are_tracked_but_excluded_from_taxable_reports(self):
        self.assertTrue(self.eng.add_investment_account("TFSA", "sheltered")[0])
        self.assertTrue(self.eng.add_holding("AAPL", "Investment: AAPL (TFSA)", "Investment — Equities",
                                             investment_account="TFSA")[0])
        self.buy("2024-01-10", "10", "1", acct="TFSA")
        ok, msg = self.eng.record_return_of_capital("AAPL", "2024-06-01", D("100"), "Cash", investment_account="TFSA")
        self.assertTrue(ok, msg)
        self.assertEqual(len(self.eng.get_realized_gains()), 1)
        self.assertEqual(self.eng.get_realized_gains(taxable_only=True), [])
        self.assertEqual(self.eng.get_distributions(taxable_only=True), [])

    def test_deemed_gain_in_lot_rows_and_csv(self):
        self.buy("2024-01-10", "10", "1")
        self.roc("2024-06-01", "100")                                         # 10 per unit; excess 90
        rows = self.eng.get_realized_lot_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["kind"], rows[0]["date_acquired"], rows[0]["days_held"], rows[0]["realized_gain"]),
                         ("roc_excess", None, None, D("90.00")))
        path = os.path.join(self.tmp, "gains.csv")
        self.eng.export_realized_lots_csv(path)
        with open(path, newline="", encoding="utf-8-sig") as f:
            out = list(csv.reader(f))
        self.assertEqual((out[1][3], out[1][9], out[1][10]), ("", "90.00", "deemed gain (ROC excess)"))


class MigrationV5Tests(DistBase):
    def test_legacy_dividends_are_backfilled_once(self):
        self.buy("2024-01-10", "10", "100")
        self.assertTrue(self.eng.record_dividend("AAPL", "2024-03-01", D("25"), "Cash")[0])
        self.assertTrue(self.eng.record_dividend_reinvestment("AAPL", "2024-04-01", D("60"), D("0.5"))[0])
        self.assertTrue(self.eng.record_dividend("AAPL", "2024-05-01", D("99"), "Cash")[0])
        self.assertTrue(self.eng.void_last_transaction("AAPL")[0])            # the 99 dividend is undone

        # rewind to a v4 install: no distribution records, no backfill marker, version 4
        conn, cur = self.gl._connect()
        cur.execute("DELETE FROM sql_investment_distributions")
        cur.execute("DELETE FROM sql_module_schema_version WHERE module = ?", (DISTRIBUTION_BACKFILL_KEY,))
        cur.execute("UPDATE sql_module_schema_version SET version = 4 WHERE module = ?", (SCHEMA_MODULE,))
        conn.commit()
        conn.close()
        self.assertEqual(self.backups(), [])

        eng = InvestmentEngine(self.gl)
        self.assertEqual(len(self.backups()), 1)
        conn, cur = self.gl._connect()
        self.assertEqual(schema_migrations.get_version(cur, SCHEMA_MODULE), INVESTMENT_MIGRATIONS[-1].version)
        self.assertEqual(schema_migrations.get_version(cur, DISTRIBUTION_BACKFILL_KEY), 1)
        conn.close()
        rows = eng.get_distributions()
        self.assertEqual([(d["date"], d["dist_type"], d["gross_amount"], d["net_amount"], d["reinvested"]) for d in rows],
                         [("2024-03-01", "dividend", D("25"), D("25"), False),
                          ("2024-04-01", "dividend", D("60.00"), D("60.00"), True)])
        InvestmentEngine(self.gl)                                              # a second start adds nothing
        self.assertEqual(len(eng.get_distributions()), 2)

    def test_fresh_install_marks_the_backfill_done_and_adds_nothing(self):
        conn, cur = self.gl._connect()
        self.assertEqual(schema_migrations.get_version(cur, DISTRIBUTION_BACKFILL_KEY), 1)
        conn.close()
        self.assertEqual(self.dist_count(), 0)

    def test_v5_upgrade_keeps_existing_sales_as_sales(self):
        self.buy("2024-01-10", "10", "100")
        self.assertTrue(self.eng.sell("AAPL", "2024-06-01", D("2"), D("130"), "Cash")[0])
        self.assertEqual(self.eng.get_realized_gains()[0]["kind"], "sale")


if __name__ == "__main__":
    unittest.main(verbosity=2)
