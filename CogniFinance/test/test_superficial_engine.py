# test_superficial_engine.py
# Engine-level tests of the superficial loss rule: detection (full, partial,
# before/after the sale, window edges, sheltered and affiliated purchases),
# applying the denied loss to cost bases, tax exclusions, undo, splits, and
# the acquisition log / history checks.
# Reuses FakeGL / helpers from test_investment_multi_account.py.
#
#   python -m unittest test_superficial_engine -v

import unittest
from decimal import Decimal

from test_investment_multi_account import Base, scalar
import schema_migrations
from investment_engine import (
    InvestmentEngine, DEFAULT_INVESTMENT_ACCOUNT, INVESTMENT_MIGRATIONS, SCHEMA_MODULE,
    REALIZED_LOSSES_ACCOUNT, REALIZED_GAINS_ACCOUNT,
)

D = Decimal
T = DEFAULT_INVESTMENT_ACCOUNT


class SLBase(Base):
    METHOD = "FIFO"

    def setUp(self):
        super().setUp()
        self.eng = InvestmentEngine(self.gl)
        self.assertTrue(self.eng.add_investment_account("TFSA", "sheltered")[0])
        self.assertTrue(self.eng.add_investment_account("Margin", "taxable")[0])
        for acct in (None, "TFSA", "Margin"):
            name = self.eng.default_ledger_account_name("AAPL", acct)
            ok, msg = self.eng.add_holding("AAPL", name, "Investment — Equities", investment_account=acct,
                                           cost_basis_method=self.METHOD)
            self.assertTrue(ok, msg)

    def buy(self, date, qty, price, acct=T, symbol="AAPL"):
        ok, msg = self.eng.buy(symbol, date, D(qty), D(price), "Cash", investment_account=acct)
        self.assertTrue(ok, msg)

    def sell(self, date, qty, price, acct=T, symbol="AAPL"):
        ok, msg = self.eng.sell(symbol, date, D(qty), D(price), "Cash", investment_account=acct)
        self.assertTrue(ok, msg)

    def analysis(self, **kw):
        return self.eng.analyze_superficial_losses(**kw)

    def lots(self, acct=T):
        return [(l.date_acquired, l.quantity, l.cost_basis_per_unit) for l in self.eng.get_open_lots("AAPL", acct)]

    def bal(self, account):
        return self.gl.balance(account)

    def loss_sale(self, qty="100", buy_price="50", sell_price="40", buy_date="2024-01-02", sell_date="2024-03-01", acct=T):
        self.buy(buy_date, qty, buy_price, acct)
        self.sell(sell_date, qty, sell_price, acct)


class DetectionTests(SLBase):
    def test_a_full_repurchase_after_the_sale(self):
        self.loss_sale()
        self.assertEqual(self.analysis(), [])                                 # nothing bought back yet
        self.buy("2024-03-10", "100", "40")
        [r] = self.analysis()
        self.assertEqual((r["symbol"], r["sale_date"], r["loss"]), ("AAPL", "2024-03-01", D("1000.00")))
        self.assertEqual((r["sold"], r["acquired"], r["held_at_end"]), (D("100"), D("100"), D("100")))
        self.assertEqual((r["denied"], r["deferrable"], r["permanent"], r["applied"], r["pending"], r["status"]),
                         (D("1000.00"), D("1000.00"), D("0"), D("0"), D("1000.00"), "pending"))
        self.assertEqual((r["window_start"], r["window_end"]), ("2024-01-31", "2024-03-31"))
        self.assertTrue(r["reliable"])
        self.assertEqual(self.eng.get_superficial_exclusions("2024-03-01", "2024-03-31"), {REALIZED_LOSSES_ACCOUNT: D("1000.00")})
        self.assertEqual(self.eng.get_superficial_exclusions("2024-01-01", "2024-02-29"), {})

    def test_a_purchase_before_the_sale_counts_too(self):
        self.buy("2024-01-02", "100", "50")
        self.buy("2024-02-20", "100", "45")
        self.sell("2024-03-01", "100", "40")                                 # FIFO sells the January lot: loss 1000
        [r] = self.analysis()
        self.assertEqual((r["denied"], r["acquired"], r["held_at_end"]), (D("1000.00"), D("100"), D("100")))

    def test_a_partial_repurchase_denies_a_proportion(self):
        self.loss_sale()
        self.buy("2024-03-10", "40", "40")
        [r] = self.analysis()
        self.assertEqual((r["denied"], r["pending"]), (D("400.00"), D("400.00")))

    def test_window_edges(self):
        for rebuy, superficial in (("2024-03-31", True), ("2024-04-01", False)):          # day 30 / day 31 after
            with self.subTest(rebuy=rebuy):
                self.tearDown(); self.setUp()
                self.loss_sale()
                self.buy(rebuy, "100", "40")
                self.assertEqual(bool(self.analysis()), superficial)
        for earlier, superficial in (("2024-01-31", True), ("2024-01-30", False)):         # day 30 / day 31 before
            with self.subTest(earlier=earlier):
                self.tearDown(); self.setUp()
                self.buy("2023-12-01", "100", "50")                                        # the shares that get sold
                self.buy(earlier, "100", "45")
                self.sell("2024-03-01", "100", "40")
                self.assertEqual(bool(self.analysis()), superficial)

    def test_not_superficial_if_the_replacement_is_gone_by_the_end_of_the_period(self):
        self.loss_sale()
        self.buy("2024-03-10", "100", "40")
        self.sell("2024-03-20", "100", "38")                                 # sold again inside the window
        self.assertEqual(self.analysis(), [])

    def test_gains_are_ignored(self):
        self.loss_sale(sell_price="60")
        self.buy("2024-03-10", "100", "60")
        self.assertEqual(self.analysis(), [])

    def test_a_loss_inside_a_sheltered_account_is_not_a_capital_loss_so_not_analysed(self):
        self.loss_sale(acct="TFSA")
        self.buy("2024-03-10", "100", "40", acct="TFSA")
        self.assertEqual(self.analysis(), [])

    def test_only_sale_dates_in_the_range_are_reported(self):
        self.loss_sale()
        self.buy("2024-03-10", "100", "40")
        self.assertEqual(len(self.analysis(start_date="2024-03-01", end_date="2024-03-01")), 1)
        self.assertEqual(self.analysis(start_date="2024-04-01"), [])
        self.assertEqual(self.analysis(end_date="2024-02-29"), [])


class WhereTheDeniedLossLandsTests(SLBase):
    def test_a_repurchase_in_a_sheltered_account_is_a_permanent_denial(self):
        self.loss_sale()
        self.buy("2024-03-10", "100", "40", acct="TFSA")
        [r] = self.analysis()
        self.assertEqual((r["denied"], r["deferrable"], r["permanent"], r["pending"], r["status"]),
                         (D("1000.00"), D("0"), D("1000.00"), D("0"), "permanent"))
        ok, msg = self.eng.apply_superficial_loss(r["realized_id"])
        self.assertFalse(ok)
        self.assertIn("permanent", msg)
        self.assertEqual(self.eng.get_superficial_exclusions("2024-03-01", "2024-03-31"), {REALIZED_LOSSES_ACCOUNT: D("1000.00")})

    def test_an_affiliated_persons_purchase_is_a_permanent_denial_and_can_be_removed(self):
        self.loss_sale()
        ok, msg = self.eng.record_affiliated_acquisition("aapl", "2024-03-10", D("100"), note="spouse")
        self.assertTrue(ok, msg)
        [r] = self.analysis()
        self.assertEqual((r["permanent"], r["deferrable"], r["status"], r["targets"][0]["kind"]),
                         (D("1000.00"), D("0"), "permanent", "affiliated"))
        [entry] = self.eng.list_affiliated_acquisitions()
        self.assertEqual((entry["symbol"], entry["date"], entry["quantity"], entry["note"]), ("AAPL", "2024-03-10", D("100"), "spouse"))
        self.assertTrue(self.eng.delete_affiliated_acquisition(entry["id"])[0])
        self.assertEqual(self.analysis(), [])
        self.assertFalse(self.eng.delete_affiliated_acquisition(entry["id"])[0])

    def test_affiliated_input_is_validated(self):
        self.assertFalse(self.eng.record_affiliated_acquisition("", "2024-03-10", D("1"))[0])
        self.assertFalse(self.eng.record_affiliated_acquisition("AAPL", "2024-03-10", D("0"))[0])
        self.assertFalse(self.eng.record_affiliated_acquisition("AAPL", "March 10", D("1"))[0])
        self.assertEqual(self.eng.list_affiliated_acquisitions(), [])

    def test_a_split_between_taxable_and_sheltered_replacements(self):
        self.loss_sale()
        self.buy("2024-03-10", "60", "40")                                   # taxable
        self.buy("2024-03-12", "40", "40", acct="TFSA")                      # sheltered
        [r] = self.analysis()
        self.assertEqual((r["denied"], r["deferrable"], r["permanent"]), (D("1000.00"), D("600.00"), D("400.00")))
        self.assertTrue(self.eng.apply_superficial_loss(r["realized_id"])[0])
        [after] = self.analysis()
        self.assertEqual((after["applied"], after["pending"], after["status"]), (D("600.00"), D("0"), "applied"))
        self.assertEqual(self.eng.get_superficial_exclusions("2024-03-01", "2024-03-31"), {REALIZED_LOSSES_ACCOUNT: D("400.00")})

    def test_replacements_in_two_taxable_positions_are_each_raised(self):
        self.loss_sale()
        self.buy("2024-03-10", "50", "40")
        self.buy("2024-03-12", "50", "40", acct="Margin")
        [r] = self.analysis()
        self.assertEqual({t["investment_account"]: t["amount"] for t in r["targets"]}, {T: D("500.00"), "Margin": D("500.00")})
        ok, msg = self.eng.apply_superficial_loss(r["realized_id"])
        self.assertTrue(ok, msg)
        self.assertEqual(self.lots(T)[0][2], D("50"))                         # 40 + 500/50
        self.assertEqual(self.lots("Margin")[0][2], D("50"))


class ApplyingTheLossTests(SLBase):
    def setUp(self):
        super().setUp()
        self.loss_sale()
        self.buy("2024-03-10", "100", "40")
        [self.r] = self.analysis()

    def test_apply_raises_the_replacement_cost_base_and_reverses_the_loss_in_the_ledger(self):
        before_asset = self.bal("Investment: AAPL")                           # 4000: the rebought shares
        ok, msg = self.eng.apply_superficial_loss(self.r["realized_id"])
        self.assertTrue(ok, msg)
        self.assertEqual(self.lots(), [("2024-03-10", D("100"), D("50"))])    # 40 + 1000/100
        self.assertEqual(self.bal("Investment: AAPL"), before_asset + D("1000"))
        self.assertEqual(self.bal(REALIZED_LOSSES_ACCOUNT), D("0"))           # the loss is no longer in the books
        [after] = self.analysis()
        self.assertEqual((after["applied"], after["pending"], after["status"]), (D("1000.00"), D("0"), "applied"))
        self.assertEqual(self.eng.get_superficial_exclusions("2024-03-01", "2024-03-31"), {})
        # the ledger entry is dated on the sale, so the loss leaves the year it was recorded in
        self.assertEqual(scalar(self.gl, "SELECT date FROM sql_transactions ORDER BY id DESC LIMIT 1"), "2024-03-01")

    def test_the_deferred_loss_comes_back_when_the_replacement_is_sold(self):
        self.assertTrue(self.eng.apply_superficial_loss(self.r["realized_id"])[0])
        self.sell("2024-06-01", "100", "45")                                  # 4500 - 5000
        gains = self.eng.get_realized_gains()
        self.assertEqual(gains[-1]["realized_gain"], D("-500.00"))

    def test_applying_twice_has_nothing_left_to_do(self):
        self.assertTrue(self.eng.apply_superficial_loss(self.r["realized_id"])[0])
        ok, msg = self.eng.apply_superficial_loss(self.r["realized_id"])
        self.assertFalse(ok)
        self.assertIn("applied", msg)
        self.assertEqual(self.lots()[0][2], D("50"))

    def test_applying_something_that_is_not_superficial_is_refused(self):
        ok, msg = self.eng.apply_superficial_loss(99999)
        self.assertFalse(ok)

    def test_the_replacement_may_be_an_average_cost_position(self):
        self.assertTrue(self.eng.add_holding("MSFT", "Investment: MSFT", "Investment — Equities", cost_basis_method="ACB")[0])
        self.buy("2024-01-02", "100", "50", symbol="MSFT")                    # pool 100 @ 50
        self.buy("2024-02-20", "100", "60", symbol="MSFT")                    # pool 200 @ 55
        self.sell("2024-03-01", "100", "40", symbol="MSFT")                   # loss 1500, pool left: 100 @ 55
        [r] = [x for x in self.analysis() if x["symbol"] == "MSFT"]
        self.assertEqual((r["loss"], r["denied"]), (D("1500.00"), D("1500.00")))
        self.assertTrue(self.eng.apply_superficial_loss(r["realized_id"])[0])
        lots = self.eng.get_open_lots("MSFT")
        self.assertEqual([(l.quantity, l.cost_basis_per_unit) for l in lots], [(D("100"), D("70"))])   # 55 + 1500/100


class UndoTests(SLBase):
    def setUp(self):
        super().setUp()
        self.loss_sale()
        self.buy("2024-03-10", "100", "40")
        [self.r] = self.analysis()
        self.assertTrue(self.eng.apply_superficial_loss(self.r["realized_id"])[0])

    def test_undoing_the_adjustment_restores_everything_and_the_loss_is_pending_again(self):
        ok, msg = self.eng.void_last_transaction("AAPL", investment_account=T)
        self.assertTrue(ok, msg)
        self.assertIn("sloss", msg)
        self.assertEqual(self.lots(), [("2024-03-10", D("100"), D("40"))])
        self.assertEqual(self.bal(REALIZED_LOSSES_ACCOUNT), D("1000.00"))
        self.assertEqual(scalar(self.gl, "SELECT COUNT(*) FROM sql_investment_superficial_applied"), 0)
        self.assertEqual(self.analysis()[0]["status"], "pending")

    def test_the_replacement_purchase_comes_off_only_after_the_adjustment(self):
        self.assertTrue(self.eng.void_last_transaction("AAPL", investment_account=T)[0])            # the adjustment
        self.assertTrue(self.eng.void_last_transaction("AAPL", investment_account=T)[0])            # the purchase
        self.assertEqual(self.analysis(), [])
        self.assertEqual(self.bal(REALIZED_LOSSES_ACCOUNT), D("1000.00"))     # the loss stands again


class IncrementalApplyTests(SLBase):
    def test_later_purchases_add_to_the_denial_and_only_the_difference_is_applied(self):
        self.loss_sale()
        self.buy("2024-03-10", "40", "40")
        [first] = self.analysis()
        self.assertEqual(first["denied"], D("400.00"))
        self.assertTrue(self.eng.apply_superficial_loss(first["realized_id"])[0])
        self.buy("2024-03-15", "60", "40")                                    # more replacement units arrive
        [second] = self.analysis()
        self.assertEqual((second["denied"], second["applied"], second["pending"], second["status"]),
                         (D("1000.00"), D("400.00"), D("600.00"), "pending"))
        self.assertTrue(self.eng.apply_superficial_loss(second["realized_id"])[0])
        [done] = self.analysis()
        self.assertEqual((done["applied"], done["pending"], done["status"]), (D("1000.00"), D("0"), "applied"))
        total_cost = sum((q * c for _d, q, c in self.lots()), D("0"))
        self.assertEqual(total_cost, D("5000.00"))                            # 4000 paid + the 1000 deferred loss
        self.assertEqual(self.bal("Investment: AAPL"), D("5000.00"))
        self.assertEqual(self.bal(REALIZED_LOSSES_ACCOUNT), D("0"))


class CrossPositionUndoTests(SLBase):
    def test_the_sale_cannot_be_undone_while_its_loss_sits_on_another_positions_cost_base(self):
        self.loss_sale()
        self.buy("2024-03-10", "100", "40", acct="Margin")
        [r] = self.analysis()
        self.assertTrue(self.eng.apply_superficial_loss(r["realized_id"])[0])
        ok, msg = self.eng.void_last_transaction("AAPL", investment_account=T)          # the loss sale is the last action here
        self.assertFalse(ok)
        self.assertIn("Undo that adjustment first", msg)
        self.assertEqual(len(self.eng.get_realized_gains()), 1)                          # nothing was undone
        self.assertTrue(self.eng.void_last_transaction("AAPL", investment_account="Margin")[0])   # the adjustment
        self.assertTrue(self.eng.void_last_transaction("AAPL", investment_account=T)[0])          # now the sale can go
        self.assertEqual(self.analysis(), [])
        self.assertEqual(self.eng.get_realized_gains(), [])


class AcquisitionLogTests(SLBase):
    def acquisitions(self):
        conn, cur = self.gl._connect()
        cur.execute("SELECT holding_id, date, quantity, kind FROM sql_investment_acquisitions ORDER BY id")
        rows = [(r[0], r[1], D(r[2]), r[3]) for r in cur.fetchall()]
        conn.close()
        return rows

    def test_buys_and_reinvestments_are_logged_and_undo_removes_them(self):
        self.buy("2024-01-02", "10", "50")
        self.assertTrue(self.eng.record_dividend_reinvestment("AAPL", "2024-02-01", D("20"), D("0.5"), investment_account=T)[0])
        self.assertEqual([(d, q, k) for _h, d, q, k in self.acquisitions()],
                         [("2024-01-02", D("10"), "buy"), ("2024-02-01", D("0.5"), "drip")])
        self.assertTrue(self.eng.void_last_transaction("AAPL", investment_account=T)[0])
        self.assertTrue(self.eng.void_last_transaction("AAPL", investment_account=T)[0])
        self.assertEqual(self.acquisitions(), [])

    def test_v6_database_is_upgraded_and_history_rebuilt_from_lots_and_sale_detail(self):
        self.buy("2024-01-02", "100", "50")
        self.buy("2024-02-01", "50", "50")
        self.sell("2024-03-01", "120", "60")                                  # consumes Jan 100 + Feb 20; Feb 30 left
        conn, cur = self.gl._connect()
        cur.execute("DROP TABLE sql_investment_acquisitions")
        cur.execute("DROP TABLE sql_investment_superficial_applied")
        cur.execute("UPDATE sql_module_schema_version SET version = 6 WHERE module = ?", (SCHEMA_MODULE,))
        conn.commit()
        conn.close()
        self.assertEqual(self.backups(), [])
        eng = InvestmentEngine(self.gl)
        self.assertEqual(len(self.backups()), 1)
        conn, cur = self.gl._connect()
        self.assertEqual(schema_migrations.get_version(cur, SCHEMA_MODULE), INVESTMENT_MIGRATIONS[-1].version)
        conn.close()
        totals = {}
        for _h, date, qty, kind in self.acquisitions():
            self.assertEqual(kind, "reconstructed")
            totals[date] = totals.get(date, D("0")) + qty
        self.assertEqual(totals, {"2024-01-02": D("100"), "2024-02-01": D("50")})
        # a later loss sale now sees the history it needs, and the units reconcile
        self.sell("2024-04-01", "30", "10")
        self.buy("2024-04-10", "30", "10")
        [r] = eng.analyze_superficial_losses()
        self.assertTrue(r["reliable"])

    def test_history_that_does_not_add_up_is_flagged_and_apply_needs_force(self):
        self.buy("2024-01-02", "100", "50")
        conn, cur = self.gl._connect()                                        # a sale from before lot detail existed
        cur.execute("INSERT INTO sql_investment_realized (holding_id, date, quantity, cost_basis, proceeds, realized_gain, "
                    "disposing_tx_id, kind) VALUES (1, '2024-03-01', '10', '500.00', '400.00', '-100.00', 999, 'sale')")
        conn.commit()
        conn.close()
        self.buy("2024-03-10", "10", "40")
        [r] = self.analysis()
        self.assertFalse(r["reliable"])
        self.assertIn("older history is incomplete", " ".join(r["review_reasons"]))
        ok, msg = self.eng.apply_superficial_loss(r["realized_id"])
        self.assertFalse(ok)
        self.assertIn("incomplete", msg)
        self.assertTrue(self.eng.apply_superficial_loss(r["realized_id"], force=True)[0])


class SplitTests(SLBase):
    def test_a_split_before_the_window_is_scaled(self):
        self.buy("2024-01-02", "100", "50")
        self.assertTrue(self.eng.record_stock_split("AAPL", "2024-02-01", D("2"), D("1"), investment_account=T)[0])
        self.sell("2024-03-01", "200", "15")                                  # 200 x (25 - 15) = 2000 loss
        self.buy("2024-03-10", "100", "15")
        [r] = self.analysis()
        self.assertEqual((r["sold"], r["acquired"], r["held_at_end"], r["denied"]), (D("200"), D("100"), D("100"), D("1000.00")))
        self.assertTrue(r["reliable"])

    def test_a_split_inside_the_window_leaves_the_proportion_unchanged(self):
        self.loss_sale()
        self.buy("2024-03-05", "40", "40")
        self.assertTrue(self.eng.record_stock_split("AAPL", "2024-03-10", D("2"), D("1"), investment_account=T)[0])
        [r] = self.analysis()
        self.assertEqual((r["sold"], r["acquired"], r["held_at_end"]), (D("200"), D("80"), D("80")))
        self.assertEqual(r["denied"], D("400.00"))                            # 80 / 200 of the loss, as 40 / 100 would be


class TaxExclusionTests(SLBase):
    def test_combined_exclusions_add_sheltered_activity_and_denied_losses(self):
        self.loss_sale()
        self.buy("2024-03-10", "100", "40")                                   # superficial: 1000 denied (pending)
        self.buy("2024-02-01", "10", "1", acct="TFSA")
        self.sell("2024-06-01", "10", "11", acct="TFSA")                      # sheltered gain 100
        merged = self.eng.get_tax_exclusions("2024-01-01", "2024-12-31")
        self.assertEqual(merged, {REALIZED_GAINS_ACCOUNT: D("100.00"), REALIZED_LOSSES_ACCOUNT: D("1000.00")})
        self.assertEqual(self.eng.get_tax_exclusions("2024-04-01", "2024-12-31"), {REALIZED_GAINS_ACCOUNT: D("100.00")})

    def test_nothing_to_exclude(self):
        self.assertEqual(self.eng.get_tax_exclusions("2024-01-01", "2024-12-31"), {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
