# test_investment_acb.py
# Tests for Step 3: the ACB (average cost) method in investment_engine.py
# -- pooling on buy/DRIP, average-cost sales, splits, undo, switching
# methods, migration v4, and how pooled sales are reported.
# Reuses FakeGL / helpers from test_investment_multi_account.py.
#
#   python -m unittest test_investment_acb -v

import csv
import os
import unittest
from decimal import Decimal

from test_investment_multi_account import Base, scalar
import schema_migrations
from investment_engine import (
    InvestmentEngine, AmbiguousHoldingError, DEFAULT_INVESTMENT_ACCOUNT, INVESTMENT_MIGRATIONS,
    SCHEMA_MODULE, VALID_COST_BASIS_METHODS,
)

D = Decimal
CENT = D("0.01")


class AcbBase(Base):
    METHOD = "ACB"

    def setUp(self):
        super().setUp()
        self.eng = InvestmentEngine(self.gl)
        ok, msg = self.eng.add_holding("AAPL", "Investment: AAPL", "Investment — Equities",
                                       cost_basis_method=self.METHOD)
        self.assertTrue(ok, msg)

    def buy(self, date, qty, price, fees="0", symbol="AAPL", acct=None):
        ok, msg = self.eng.buy(symbol, date, D(qty), D(price), "Cash", fees=D(fees), investment_account=acct)
        self.assertTrue(ok, msg)

    def sell(self, date, qty, price, fees="0", symbol="AAPL", acct=None, selections=None):
        return self.eng.sell(symbol, date, D(qty), D(price), "Cash", fees=D(fees),
                             specific_selections=selections, investment_account=acct)

    def lots(self, symbol="AAPL", acct=None):
        return [(l.date_acquired, l.quantity, l.cost_basis_per_unit) for l in self.eng.get_open_lots(symbol, acct)]

    def lot_count(self):
        return scalar(self.gl, "SELECT COUNT(*) FROM sql_investment_lots")

    def total_cost(self, symbol="AAPL", acct=None):
        return sum((q * c for _d, q, c in self.lots(symbol, acct)), D("0"))


class PoolingAndSalesTests(AcbBase):
    def test_buys_merge_into_one_lot_at_the_average_cost(self):
        self.buy("2024-01-05", "100", "10")
        self.assertEqual(self.lot_count(), 1)
        self.buy("2024-02-05", "50", "13")
        self.assertEqual(self.lot_count(), 1)
        self.assertEqual(self.lots(), [("2024-02-05", D("150"), D("11"))])

    def test_classic_acb_sequence(self):
        # buy 100 @ 10, buy 50 @ 13  -> 150 units, ACB 11.00
        self.buy("2024-01-05", "100", "10")
        self.buy("2024-02-05", "50", "13")
        # sell 60 @ 15 -> gain 60 * (15 - 11) = 240; 90 left at 11
        ok, msg = self.sell("2024-03-01", "60", "15")
        self.assertTrue(ok, msg)
        self.assertEqual(self.eng.get_realized_gains()[-1]["realized_gain"], D("240.00"))
        self.assertEqual(self.lots()[0][1:], (D("90"), D("11")))
        # buy 30 @ 12 -> (990 + 360) / 120 = 11.25
        self.buy("2024-04-01", "30", "12")
        self.assertEqual(self.lots()[0][1:], (D("120"), D("11.25")))
        # sell all 120 @ 10 -> loss 120 * (10 - 11.25) = -150
        self.assertTrue(self.sell("2024-05-01", "120", "10")[0])
        self.assertEqual(self.eng.get_realized_gains()[-1]["realized_gain"], D("-150.00"))
        self.assertEqual(self.lot_count(), 0)
        self.assertEqual(self.gl.balance("Investment: AAPL"), D("0.00"))   # asset account fully relieved

    def test_fees_are_folded_into_cost_and_reduce_proceeds(self):
        self.buy("2024-01-05", "10", "100", fees="10")                      # cost 1010 -> 101/unit
        self.assertEqual(self.lots()[0][2], D("101"))
        self.assertTrue(self.sell("2024-02-01", "5", "120", fees="5")[0])   # proceeds 595, cost 505
        sale = self.eng.get_realized_gains()[0]
        self.assertEqual((sale["cost_basis"], sale["proceeds"], sale["realized_gain"]),
                         (D("505.00"), D("595.00"), D("90.00")))

    def test_awkward_fractions_stay_consistent_through_a_full_liquidation(self):
        self.buy("2024-01-01", "3", "33.33")
        self.buy("2024-01-02", "7", "41.17")
        self.buy("2024-01-03", "11", "17.77")
        bought = D("3") * D("33.33") + D("7") * D("41.17") + D("11") * D("17.77")
        self.assertTrue(self.sell("2024-02-01", "4", "50")[0])
        self.assertTrue(self.sell("2024-02-02", "5", "20.5")[0])
        self.assertTrue(self.sell("2024-02-03", "12", "30.1")[0])           # the rest
        self.assertEqual(self.lot_count(), 0)
        sales = self.eng.get_realized_gains()
        self.assertLessEqual(abs(sum(s["cost_basis"] for s in sales) - bought), D("0.02"))
        self.assertLessEqual(abs(self.gl.balance("Investment: AAPL")), D("0.02"))
        for s in sales:
            self.assertEqual(s["realized_gain"], s["proceeds"] - s["cost_basis"])

    def test_selling_more_than_held_is_refused_and_posts_nothing(self):
        self.buy("2024-01-05", "10", "100")
        before = self.gl.balance("Investment: AAPL")
        ok, msg = self.sell("2024-02-01", "11", "100")
        self.assertFalse(ok)
        self.assertEqual(self.gl.balance("Investment: AAPL"), before)
        self.assertEqual(self.lots()[0][1], D("10"))

    def test_specific_lot_selection_is_refused_for_acb(self):
        self.buy("2024-01-05", "10", "100")
        lot_id = self.eng.get_open_lots("AAPL")[0].id
        ok, msg = self.sell("2024-02-01", "1", "100", selections=[(lot_id, D("1"))])
        self.assertFalse(ok)
        self.assertIn("ACB", msg)
        self.assertEqual(self.eng.get_realized_gains(), [])

    def test_dividend_reinvestment_joins_the_pool(self):
        self.buy("2024-01-05", "10", "100")
        ok, msg = self.eng.record_dividend_reinvestment("AAPL", "2024-03-01", D("60"), D("0.5"))
        self.assertTrue(ok, msg)
        self.assertEqual(self.lot_count(), 1)
        date, qty, cpu = self.lots()[0]
        self.assertEqual((date, qty), ("2024-03-01", D("10.5")))
        self.assertEqual((qty * cpu).quantize(CENT), D("1060.00"))

    def test_each_position_has_its_own_pool(self):
        self.assertTrue(self.eng.add_investment_account("TFSA", "sheltered")[0])
        self.assertTrue(self.eng.add_holding("AAPL", "Investment: AAPL (TFSA)", "Investment — Equities",
                                             cost_basis_method="ACB", investment_account="TFSA")[0])
        self.buy("2024-01-05", "10", "100", acct=DEFAULT_INVESTMENT_ACCOUNT)
        self.buy("2024-01-05", "10", "200", acct="TFSA")
        self.buy("2024-02-05", "10", "120", acct=DEFAULT_INVESTMENT_ACCOUNT)
        self.assertEqual(self.lots(acct=DEFAULT_INVESTMENT_ACCOUNT)[0][1:], (D("20"), D("110")))
        self.assertEqual(self.lots(acct="TFSA")[0][1:], (D("10"), D("200")))


class ReportingTests(AcbBase):
    def test_pooled_sales_have_no_acquisition_date_or_holding_period(self):
        self.buy("2024-01-05", "10", "100")
        self.buy("2024-02-05", "10", "120")
        self.assertTrue(self.sell("2024-06-01", "5", "150")[0])
        sale = self.eng.get_realized_gains(include_lots=True)[0]
        self.assertTrue(sale["pooled"])
        self.assertEqual((sale["lot_count"], sale["acquired_first"], sale["acquired_last"]), (1, None, None))
        self.assertTrue(sale["lots"][0]["pooled"])
        row = self.eng.get_realized_lot_rows()[0]
        self.assertTrue(row["pooled"])
        self.assertTrue(row["lot_detail"])
        self.assertIsNone(row["date_acquired"])
        self.assertIsNone(row["days_held"])
        self.assertEqual(row["cost_basis"], D("550.00"))                    # 5 x average 110

    def test_csv_marks_pooled_rows_and_leaves_acquired_blank(self):
        self.buy("2024-01-05", "10", "100")
        self.sell("2024-06-01", "5", "150")
        path = os.path.join(self.tmp, "acb.csv")
        self.eng.export_realized_lots_csv(path)
        with open(path, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        self.assertEqual((rows[1][3], rows[1][5], rows[1][10]), ("", "", "pooled (ACB)"))

    def test_fifo_sales_are_not_flagged_as_pooled(self):
        ok, _ = self.eng.add_holding("MSFT", "Investment: MSFT", "Investment — Equities", cost_basis_method="FIFO")
        self.assertTrue(ok)
        self.buy("2024-01-05", "10", "100", symbol="MSFT")
        self.assertTrue(self.sell("2024-06-01", "5", "150", symbol="MSFT")[0])
        sale = self.eng.get_realized_gains()[0]
        self.assertFalse(sale["pooled"])
        self.assertEqual(sale["acquired_first"], "2024-01-05")


class SplitTests(AcbBase):
    def test_split_scales_the_pool_and_keeps_total_cost(self):
        self.buy("2024-01-10", "10", "100")
        ok, msg = self.eng.record_stock_split("AAPL", "2024-03-01", D("2"), D("1"))
        self.assertTrue(ok, msg)
        date, qty, cpu = self.lots()[0]
        self.assertEqual((qty, cpu), (D("20"), D("50")))
        self.assertEqual(self.total_cost(), D("1000"))

    def test_split_refused_when_the_pool_includes_purchases_on_or_after_the_split_date(self):
        self.buy("2024-01-10", "10", "100")
        self.buy("2024-03-10", "10", "120")
        before = self.lots()
        ok, msg = self.eng.record_stock_split("AAPL", "2024-03-01", D("2"), D("1"))
        self.assertFalse(ok)
        self.assertIn("ACB", msg)
        self.assertEqual(self.lots(), before)
        self.assertEqual(self.eng.get_corporate_actions("AAPL"), [])
        # Following the advice works: undo the later buy, split, re-enter it.
        self.assertTrue(self.eng.void_last_transaction("AAPL")[0])
        self.assertTrue(self.eng.record_stock_split("AAPL", "2024-03-01", D("2"), D("1"))[0])
        self.buy("2024-03-10", "10", "120")
        self.assertEqual(self.lots()[0][1], D("30"))

    def test_sales_after_a_split_use_the_scaled_average(self):
        self.buy("2024-01-10", "10", "100")
        self.eng.record_stock_split("AAPL", "2024-03-01", D("2"), D("1"))
        self.assertTrue(self.sell("2024-04-01", "5", "60")[0])
        self.assertEqual(self.eng.get_realized_gains()[0]["realized_gain"], D("50.00"))   # 5 x (60 - 50)


class UndoTests(AcbBase):
    def test_undo_a_sale_restores_the_pool(self):
        self.buy("2024-01-05", "100", "10")
        self.buy("2024-02-05", "50", "13")
        before = self.lots()
        self.assertTrue(self.sell("2024-03-01", "60", "15")[0])
        self.assertTrue(self.eng.void_last_transaction("AAPL")[0])
        self.assertEqual(self.lots(), before)
        self.assertEqual(self.eng.get_realized_gains(), [])
        self.assertEqual(scalar(self.gl, "SELECT COUNT(*) FROM sql_investment_realized_lots"), 0)

    def test_undo_a_buy_restores_the_previous_average(self):
        self.buy("2024-01-05", "100", "10")
        before = self.lots()
        self.buy("2024-02-05", "50", "13")
        self.assertTrue(self.eng.void_last_transaction("AAPL")[0])
        self.assertEqual(self.lots(), before)

    def test_undo_a_reinvestment_restores_the_pool(self):
        self.buy("2024-01-05", "10", "100")
        before = self.lots()
        self.eng.record_dividend_reinvestment("AAPL", "2024-03-01", D("60"), D("0.5"))
        self.assertTrue(self.eng.void_last_transaction("AAPL")[0])
        self.assertEqual(self.lots(), before)

    def test_full_unwind_back_to_empty(self):
        self.buy("2024-01-05", "100", "10")
        self.buy("2024-02-05", "50", "13")
        self.sell("2024-03-01", "60", "15")
        for _ in range(3):
            self.assertTrue(self.eng.void_last_transaction("AAPL")[0])
        self.assertEqual(self.lot_count(), 0)
        self.assertEqual(self.gl.balance("Investment: AAPL"), D("0.00"))


class SwitchMethodTests(AcbBase):
    METHOD = "FIFO"

    def three_lots(self):
        self.buy("2024-01-05", "10", "100")
        self.buy("2024-02-05", "5", "120")
        self.buy("2024-03-05", "5", "90")

    def test_switching_to_acb_pools_lots_and_keeps_total_cost(self):
        self.three_lots()
        self.assertTrue(self.sell("2024-04-01", "4", "130")[0])             # FIFO sale: cost 400
        history = self.eng.get_realized_gains()
        self.assertEqual(self.lot_count(), 3)
        self.assertEqual(self.total_cost(), D("1650"))                      # 6x100 + 5x120 + 5x90

        ok, msg = self.eng.set_cost_basis_method("AAPL", "ACB")
        self.assertTrue(ok, msg)
        self.assertIn("3 open lots", msg)
        self.assertEqual(self.eng.get_holding("AAPL").cost_basis_method, "ACB")
        self.assertEqual(self.lot_count(), 1)
        date, qty, cpu = self.lots()[0]
        self.assertEqual((date, qty, cpu), ("2024-03-05", D("16"), D("103.125")))
        self.assertEqual(self.total_cost(), D("1650"))
        self.assertEqual(self.eng.get_realized_gains(), history)            # past sales untouched
        # audit trail
        conn, cur = self.gl._connect()
        cur.execute("SELECT from_method, to_method, lots_pooled, quantity, total_cost_basis "
                    "FROM sql_investment_method_changes")
        rows = cur.fetchall()
        conn.close()
        self.assertEqual([(r[0], r[1], r[2], D(r[3]), D(r[4])) for r in rows],
                         [("FIFO", "ACB", 3, D("16"), D("1650"))])
        # and the next sale uses the pooled average: 8 x 103.125 = 825
        self.assertTrue(self.sell("2024-05-01", "8", "120")[0])
        last = self.eng.get_realized_gains()[-1]
        self.assertEqual((last["cost_basis"], last["realized_gain"], last["pooled"]),
                         (D("825.00"), D("135.00"), True))

    def test_switching_with_a_single_lot_changes_only_the_method(self):
        self.buy("2024-01-05", "10", "100")
        ok, msg = self.eng.set_cost_basis_method("AAPL", "ACB")
        self.assertTrue(ok, msg)
        self.assertNotIn("Merged", msg)
        self.assertEqual(self.lots(), [("2024-01-05", D("10"), D("100"))])

    def test_switching_away_from_acb_keeps_the_pool_as_one_lot(self):
        self.three_lots()
        self.eng.set_cost_basis_method("AAPL", "ACB")
        ok, msg = self.eng.set_cost_basis_method("AAPL", "FIFO")
        self.assertTrue(ok, msg)
        self.assertEqual(self.lot_count(), 1)
        self.buy("2024-06-01", "10", "200")                                 # FIFO again: a new separate lot
        self.assertEqual(self.lot_count(), 2)
        self.assertTrue(self.sell("2024-07-01", "5", "150")[0])
        self.assertFalse(self.eng.get_realized_gains()[-1]["pooled"])

    def test_refusals(self):
        self.three_lots()
        self.assertFalse(self.eng.set_cost_basis_method("AAPL", "LIFO")[0])
        ok, msg = self.eng.set_cost_basis_method("AAPL", "FIFO")
        self.assertFalse(ok)
        self.assertIn("already uses", msg)
        self.assertFalse(self.eng.set_cost_basis_method("NOPE", "ACB")[0])
        self.assertEqual(self.lot_count(), 3)
        self.assertEqual(scalar(self.gl, "SELECT COUNT(*) FROM sql_investment_method_changes"), 0)

    def test_ambiguous_symbol_needs_an_account(self):
        self.assertTrue(self.eng.add_investment_account("TFSA", "sheltered")[0])
        self.assertTrue(self.eng.add_holding("AAPL", "Investment: AAPL (TFSA)", "Investment — Equities",
                                             investment_account="TFSA")[0])
        ok, msg = self.eng.set_cost_basis_method("AAPL", "ACB")
        self.assertFalse(ok)
        self.assertIn("more than one account", msg)
        ok, msg = self.eng.set_cost_basis_method("AAPL", "ACB", investment_account="TFSA")
        self.assertTrue(ok, msg)
        self.assertEqual(self.eng.get_holding("AAPL", "TFSA").cost_basis_method, "ACB")
        self.assertEqual(self.eng.get_holding("AAPL", DEFAULT_INVESTMENT_ACCOUNT).cost_basis_method, "FIFO")

    def test_methods_accepted_by_add_holding(self):
        self.assertIn("ACB", VALID_COST_BASIS_METHODS)
        self.assertFalse(self.eng.add_holding("X", "Investment: X", "Investment — Equities",
                                              cost_basis_method="LIFO")[0])


class MigrationV4Tests(AcbBase):
    def test_v3_database_upgrades_with_a_backup_and_keeps_existing_detail(self):
        self.buy("2024-01-10", "10", "100")
        # rewind to a v3 install: realized_lots without 'pooled', no method-change table
        conn, cur = self.gl._connect()
        cur.execute("INSERT INTO sql_investment_realized (holding_id, date, quantity, cost_basis, proceeds, "
                    "realized_gain, disposing_tx_id) VALUES (1, '2024-06-01', '2', '200.00', '260.00', '60.00', 99)")
        rid = cur.lastrowid
        cur.execute("DROP TABLE sql_investment_realized_lots")
        cur.execute("""CREATE TABLE sql_investment_realized_lots (
            id INTEGER PRIMARY KEY AUTOINCREMENT, realized_id INTEGER NOT NULL, date_acquired TEXT NOT NULL,
            quantity TEXT NOT NULL, cost_basis TEXT NOT NULL, proceeds TEXT NOT NULL,
            realized_gain TEXT NOT NULL, acquiring_tx_id INTEGER)""")
        cur.execute("INSERT INTO sql_investment_realized_lots (realized_id, date_acquired, quantity, cost_basis, "
                    "proceeds, realized_gain, acquiring_tx_id) VALUES (?, '2024-01-10', '2', '200.00', '260.00', '60.00', 1)",
                    (rid,))
        cur.execute("DROP TABLE sql_investment_method_changes")
        cur.execute("UPDATE sql_module_schema_version SET version = 3 WHERE module = ?", (SCHEMA_MODULE,))
        conn.commit()
        conn.close()
        self.assertEqual(self.backups(), [])

        eng = InvestmentEngine(self.gl)
        self.assertEqual(len(self.backups()), 1)
        conn, cur = self.gl._connect()
        self.assertEqual(schema_migrations.get_version(cur, SCHEMA_MODULE), INVESTMENT_MIGRATIONS[-1].version)
        conn.close()
        sale = eng.get_realized_gains(include_lots=True)[0]
        self.assertEqual((sale["lot_count"], sale["pooled"]), (1, False))   # existing detail: not pooled
        self.assertEqual(sale["acquired_first"], "2024-01-10")
        self.assertEqual(scalar(self.gl, "SELECT COUNT(*) FROM sql_investment_method_changes"), 0)
        # ACB works on the upgraded database
        self.assertTrue(eng.sell("AAPL", "2024-07-01", D("3"), D("140"), "Cash")[0])
        self.assertTrue(eng.get_realized_gains()[-1]["pooled"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
