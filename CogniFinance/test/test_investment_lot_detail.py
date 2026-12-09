# test_investment_lot_detail.py
# Tests for Step 2: per-lot detail on realized sales (migration v3, exact
# allocation of cost/proceeds across consumed lots, undo, export).
# Reuses FakeGL / helpers from test_investment_multi_account.py (same folder).
#
#   python -m unittest test_investment_lot_detail -v

import csv
import os
import sqlite3
import unittest
from decimal import Decimal

from test_investment_multi_account import (  # also registers the currency stub when needed
    Base, FakeGL, scalar, seed_legacy,
)
import schema_migrations
from investment_engine import (
    InvestmentEngine, DEFAULT_INVESTMENT_ACCOUNT, INVESTMENT_MIGRATIONS, SCHEMA_MODULE,
    REALIZED_GAINS_ACCOUNT,
)

D = Decimal


class LotDetailBase(Base):
    def setUp(self):
        super().setUp()
        self.eng = InvestmentEngine(self.gl)
        ok, msg = self.eng.add_holding("AAPL", "Investment: AAPL", "Investment — Equities")
        self.assertTrue(ok, msg)

    def buy(self, date, qty, price, fees="0", symbol="AAPL", acct=None):
        ok, msg = self.eng.buy(symbol, date, D(qty), D(price), "Cash", fees=D(fees), investment_account=acct)
        self.assertTrue(ok, msg)
        return self.gl.get_last_transaction().id

    def sell(self, date, qty, price, fees="0", symbol="AAPL", acct=None, selections=None):
        return self.eng.sell(symbol, date, D(qty), D(price), "Cash", fees=D(fees),
                             specific_selections=selections, investment_account=acct)

    def lots_table(self):
        conn, cur = self.gl._connect()
        cur.execute("SELECT date_acquired, quantity, acquiring_tx_id FROM sql_investment_lots ORDER BY id")
        rows = [(r[0], D(r[1]), r[2]) for r in cur.fetchall()]
        conn.close()
        return rows


class AllocationTests(LotDetailBase):
    def test_fifo_sale_across_lots_sums_exactly_to_the_sale(self):
        self.buy("2024-01-10", "10", "100")
        self.buy("2024-02-10", "5", "120", fees="4.95")      # awkward per-unit cost
        self.buy("2024-03-10", "8", "90.333")
        ok, msg = self.sell("2024-09-01", "20", "133.37", fees="7.13")
        self.assertTrue(ok, msg)

        sale = self.eng.get_realized_gains(include_lots=True)[0]
        lots = sale["lots"]
        self.assertEqual([(l["date_acquired"], l["quantity"]) for l in lots],
                         [("2024-01-10", D("10")), ("2024-02-10", D("5")), ("2024-03-10", D("5"))])
        self.assertEqual(sum(l["cost_basis"] for l in lots), sale["cost_basis"])
        self.assertEqual(sum(l["proceeds"] for l in lots), sale["proceeds"])
        self.assertEqual(sum(l["realized_gain"] for l in lots), sale["realized_gain"])
        self.assertTrue(all(l["realized_gain"] == l["proceeds"] - l["cost_basis"] for l in lots))
        self.assertEqual(sale["lot_count"], 3)
        self.assertEqual((sale["acquired_first"], sale["acquired_last"]), ("2024-01-10", "2024-03-10"))
        # what's left in the lot table: 3 units of the last lot
        self.assertEqual([(d, q) for d, q, _ in self.lots_table()], [("2024-03-10", D("3"))])

    def test_each_lots_share_is_within_a_cent_of_its_true_value(self):
        self.buy("2024-01-10", "7", "33.333")
        self.buy("2024-02-10", "3", "41.117", fees="1.01")
        self.buy("2024-03-10", "9", "29.999")
        fees, price, qty = D("2.37"), D("37.777"), D("17")
        self.assertTrue(self.sell("2024-09-01", "17", "37.777", fees="2.37")[0])
        open_costs = {"2024-01-10": D("33.333"),
                      "2024-02-10": (D("3") * D("41.117") + D("1.01")) / D("3"),
                      "2024-03-10": D("29.999")}
        net_per_unit = price - fees / qty
        for lot in self.eng.get_realized_gains(include_lots=True)[0]["lots"]:
            true_cost = lot["quantity"] * open_costs[lot["date_acquired"]]
            true_proceeds = lot["quantity"] * net_per_unit
            self.assertLessEqual(abs(lot["cost_basis"] - true_cost), D("0.01"))
            self.assertLessEqual(abs(lot["proceeds"] - true_proceeds), D("0.01"))

    def test_partial_lot_consumption_leaves_the_rest_open(self):
        self.buy("2024-01-10", "10", "100")
        self.assertTrue(self.sell("2024-06-01", "4", "150")[0])
        lots = self.eng.get_realized_gains(include_lots=True)[0]["lots"]
        self.assertEqual(len(lots), 1)
        self.assertEqual((lots[0]["quantity"], lots[0]["cost_basis"], lots[0]["proceeds"], lots[0]["realized_gain"]),
                         (D("4"), D("400.00"), D("600.00"), D("200.00")))
        self.assertEqual(self.eng.get_quantity_held("AAPL"), D("6"))

    def test_two_sales_keep_their_own_detail(self):
        self.buy("2024-01-10", "10", "100")
        self.buy("2024-02-10", "10", "200")
        self.sell("2024-06-01", "12", "250")
        self.sell("2024-06-01", "5", "260")
        first, second = self.eng.get_realized_gains(include_lots=True)
        self.assertEqual([(l["date_acquired"], l["quantity"]) for l in first["lots"]],
                         [("2024-01-10", D("10")), ("2024-02-10", D("2"))])
        self.assertEqual([(l["date_acquired"], l["quantity"]) for l in second["lots"]],
                         [("2024-02-10", D("5"))])
        self.assertEqual(self.eng.get_realized_lots(second["id"])[0]["quantity"], D("5"))

    def test_lot_gains_add_up_to_what_hit_the_ledger(self):
        self.buy("2024-01-10", "10", "100")
        self.buy("2024-02-10", "10", "110")
        self.assertTrue(self.sell("2024-06-01", "15", "140", fees="3.33")[0])
        lot_total = sum(l["realized_gain"] for l in self.eng.get_realized_gains(include_lots=True)[0]["lots"])
        self.assertEqual(-self.gl.balance(REALIZED_GAINS_ACCOUNT), lot_total)


class SpecificLotTests(LotDetailBase):
    def setUp(self):
        super().setUp()
        ok, msg = self.eng.add_holding("MSFT", "Investment: MSFT", "Investment — Equities",
                                       cost_basis_method="SPECIFIC")
        self.assertTrue(ok, msg)

    def test_specific_sale_records_exactly_the_chosen_lots(self):
        self.buy("2024-01-10", "10", "100", symbol="MSFT")
        self.buy("2024-02-10", "10", "200", symbol="MSFT")
        lots = self.eng.get_open_lots("MSFT")
        newest = [l for l in lots if l.date_acquired == "2024-02-10"][0]
        ok, msg = self.sell("2024-06-01", "4", "250", symbol="MSFT", selections=[(newest.id, D("4"))])
        self.assertTrue(ok, msg)
        detail = self.eng.get_realized_gains(include_lots=True)[0]["lots"]
        self.assertEqual([(l["date_acquired"], l["quantity"], l["cost_basis"]) for l in detail],
                         [("2024-02-10", D("4"), D("800.00"))])

    def test_selection_total_must_match_the_sale_quantity(self):
        self.buy("2024-01-10", "10", "100", symbol="MSFT")
        lot = self.eng.get_open_lots("MSFT")[0]
        before = self.gl.balance("Investment: MSFT")
        ok, msg = self.sell("2024-06-01", "5", "150", symbol="MSFT", selections=[(lot.id, D("3"))])
        self.assertFalse(ok)
        self.assertIn("must match", msg)
        self.assertEqual(self.gl.balance("Investment: MSFT"), before)       # nothing posted
        self.assertEqual(self.eng.get_realized_gains(), [])
        self.assertEqual(self.eng.get_quantity_held("MSFT"), D("10"))


class AcquiringTxAndUndoTests(LotDetailBase):
    def test_remaining_lots_keep_their_acquiring_transaction_after_a_sale(self):
        tx1 = self.buy("2024-01-10", "10", "100")
        tx2 = self.buy("2024-02-10", "10", "110")
        self.assertEqual([t for _, _, t in self.lots_table()], [tx1, tx2])
        self.assertTrue(self.sell("2024-06-01", "12", "150")[0])
        self.assertEqual([(d, q, t) for d, q, t in self.lots_table()], [("2024-02-10", D("8"), tx2)])
        lots = self.eng.get_realized_gains(include_lots=True)[0]["lots"]
        self.assertEqual([l["acquiring_tx_id"] for l in lots], [tx1, tx2])

    def test_undoing_a_sale_removes_its_detail_and_restores_lots_with_their_acquiring_tx(self):
        tx1 = self.buy("2024-01-10", "10", "100")
        tx2 = self.buy("2024-02-10", "10", "110")
        before = self.lots_table()
        self.assertTrue(self.sell("2024-06-01", "12", "150")[0])
        ok, msg = self.eng.void_last_transaction("AAPL")
        self.assertTrue(ok, msg)
        self.assertEqual(self.lots_table(), before)
        self.assertEqual(before[0][2], tx1)
        self.assertEqual(self.eng.get_realized_gains(), [])
        self.assertEqual(scalar(self.gl, "SELECT COUNT(*) FROM sql_investment_realized_lots"), 0)
        # and the same sale can be entered again cleanly
        self.assertTrue(self.sell("2024-06-01", "12", "150")[0])
        self.assertEqual(self.eng.get_realized_gains()[0]["lot_count"], 2)

    def test_undoing_a_buy_keeps_the_other_lots_acquiring_transactions(self):
        tx1 = self.buy("2024-01-10", "10", "100")
        self.buy("2024-02-10", "10", "110")
        self.assertTrue(self.eng.void_last_transaction("AAPL")[0])
        self.assertEqual(self.lots_table(), [("2024-01-10", D("10"), tx1)])

    def test_undo_only_touches_the_undone_sales_detail(self):
        self.buy("2024-01-10", "20", "100")
        self.sell("2024-05-01", "5", "120")
        self.sell("2024-06-01", "5", "130")
        self.assertTrue(self.eng.void_last_transaction("AAPL")[0])
        remaining = self.eng.get_realized_gains(include_lots=True)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["date"], "2024-05-01")
        self.assertEqual(len(remaining[0]["lots"]), 1)

    def test_old_undo_snapshots_without_acquiring_ids_still_restore(self):
        # A snapshot written before this version has no acquiring_tx_id keys.
        self.buy("2024-01-10", "10", "100")
        self.sell("2024-06-01", "4", "150")
        conn, cur = self.gl._connect()
        cur.execute("UPDATE sql_investment_tx_log SET lots_before = ? WHERE action = 'sell'",
                    ('[{"date_acquired": "2024-01-10", "quantity": "10", "cost_basis_per_unit": "100"}]',))
        conn.commit()
        conn.close()
        ok, msg = self.eng.void_last_transaction("AAPL")
        self.assertTrue(ok, msg)
        self.assertEqual(self.lots_table(), [("2024-01-10", D("10"), None)])


class LegacyAndMigrationTests(LotDetailBase):
    def test_sale_without_detail_is_reported_as_unavailable_not_guessed(self):
        self.buy("2024-01-10", "10", "100")
        conn, cur = self.gl._connect()
        cur.execute("INSERT INTO sql_investment_realized (holding_id, date, quantity, cost_basis, proceeds, "
                    "realized_gain, disposing_tx_id) VALUES (1, '2023-12-01', '2', '200.00', '260.00', '60.00', 999)")
        conn.commit()
        conn.close()
        sale = self.eng.get_realized_gains(include_lots=True)[0]
        self.assertEqual((sale["lot_count"], sale["lots"], sale["acquired_first"]), (0, [], None))
        row = self.eng.get_realized_lot_rows()[0]
        self.assertFalse(row["lot_detail"])
        self.assertIsNone(row["date_acquired"])
        self.assertIsNone(row["days_held"])
        self.assertEqual(row["realized_gain"], D("60.00"))

    def test_v2_database_upgrades_with_a_backup_and_keeps_its_sales(self):
        self.buy("2024-01-10", "10", "100")
        self.sell("2024-06-01", "2", "130")
        # Rewind to what a Step 1 install looks like: no lot-detail table, version 2, one old sale.
        conn, cur = self.gl._connect()
        cur.execute("DROP TABLE sql_investment_realized_lots")
        cur.execute("DELETE FROM sql_module_schema_version WHERE module = ?", (SCHEMA_MODULE,))
        cur.execute("INSERT INTO sql_module_schema_version (module, version) VALUES (?, 2)", (SCHEMA_MODULE,))
        conn.commit()
        conn.close()
        self.assertEqual(self.backups(), [])

        eng = InvestmentEngine(self.gl)
        self.assertEqual(len(self.backups()), 1)
        conn, cur = self.gl._connect()
        self.assertEqual(schema_migrations.get_version(cur, SCHEMA_MODULE), INVESTMENT_MIGRATIONS[-1].version)
        conn.close()
        sale = eng.get_realized_gains()[0]
        self.assertEqual((sale["realized_gain"], sale["lot_count"]), (D("60.00"), 0))
        # new sales after the upgrade do get detail
        self.assertTrue(eng.sell("AAPL", "2024-07-01", D("3"), D("140"), "Cash")[0])
        self.assertEqual([r["lot_count"] for r in eng.get_realized_gains()], [0, 1])

    def test_pre_runner_install_goes_straight_to_latest(self):
        fresh_dir = os.path.join(self.tmp, "legacy_install")
        os.makedirs(fresh_dir)
        gl = FakeGL(fresh_dir)
        gl.backup_dir = os.path.join(fresh_dir, "backups")
        seed_legacy(gl)                                   # the original (v1) schema, with data
        eng = InvestmentEngine(gl)
        conn, cur = gl._connect()
        self.assertEqual(schema_migrations.get_version(cur, SCHEMA_MODULE), INVESTMENT_MIGRATIONS[-1].version)
        conn.close()
        self.assertEqual(len(os.listdir(gl.backup_dir)), 1)       # one backup for the whole jump
        sale = eng.get_realized_gains()[0]
        self.assertEqual((sale["symbol"], sale["lot_count"]), ("AAPL", 0))
        self.assertEqual(eng.get_quantity_held("AAPL"), D("10"))


class ExportTests(LotDetailBase):
    def setUp(self):
        super().setUp()
        self.assertTrue(self.eng.add_investment_account("TFSA", "sheltered")[0])
        self.assertTrue(self.eng.add_holding("AAPL", "Investment: AAPL (TFSA)", "Investment — Equities",
                                             investment_account="TFSA")[0])
        self.buy("2024-01-10", "10", "100", acct=DEFAULT_INVESTMENT_ACCOUNT)
        self.buy("2024-03-01", "10", "120", acct=DEFAULT_INVESTMENT_ACCOUNT)
        self.buy("2024-01-10", "10", "100", acct="TFSA")
        self.sell("2024-05-01", "12", "150", acct=DEFAULT_INVESTMENT_ACCOUNT)   # taxable, 2 lots
        self.sell("2025-02-01", "4", "160", acct=DEFAULT_INVESTMENT_ACCOUNT)    # taxable, 1 lot
        self.sell("2024-06-01", "5", "170", acct="TFSA")                        # sheltered

    def test_flat_rows_have_days_held_and_respect_filters(self):
        rows = self.eng.get_realized_lot_rows()
        self.assertEqual(len(rows), 4)            # taxable sales: 2 lots + 1 lot; TFSA sale: 1 lot
        first = rows[0]
        self.assertEqual((first["date_acquired"], first["date_sold"], first["days_held"]),
                         ("2024-01-10", "2024-05-01", 112))
        taxable = self.eng.get_realized_lot_rows(taxable_only=True)
        self.assertEqual({r["investment_account"] for r in taxable}, {DEFAULT_INVESTMENT_ACCOUNT})
        in_2024 = self.eng.get_realized_lot_rows("2024-01-01", "2024-12-31")
        self.assertEqual({r["date_sold"] for r in in_2024}, {"2024-05-01", "2024-06-01"})
        self.assertEqual(len(self.eng.get_realized_lot_rows("2024-01-01", "2024-12-31", taxable_only=True)), 2)

    def test_csv_export(self):
        path = os.path.join(self.tmp, "out.csv")
        n = self.eng.export_realized_lots_csv(path, taxable_only=True)
        self.assertEqual(n, 3)
        with open(path, "rb") as fh:
            raw = fh.read()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))                       # BOM for Excel
        with open(path, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        self.assertEqual(rows[0], ["Symbol", "Account", "Tax Status", "Date Acquired", "Date Sold", "Days Held",
                                   "Quantity", "Cost Basis", "Proceeds", "Realized Gain", "Lot Detail"])
        self.assertEqual(len(rows), 4)
        self.assertEqual(rows[1][:6], ["AAPL", DEFAULT_INVESTMENT_ACCOUNT, "taxable", "2024-01-10", "2024-05-01", "112"])
        self.assertEqual(rows[1][10], "yes")

    def test_csv_export_marks_sales_without_detail(self):
        conn, cur = self.gl._connect()
        cur.execute("INSERT INTO sql_investment_realized (holding_id, date, quantity, cost_basis, proceeds, "
                    "realized_gain, disposing_tx_id) VALUES (1, '2023-12-01', '2', '200.00', '260.00', '60.00', 999)")
        conn.commit()
        conn.close()
        path = os.path.join(self.tmp, "legacy.csv")
        self.eng.export_realized_lots_csv(path, "2023-01-01", "2023-12-31")
        with open(path, newline="", encoding="utf-8-sig") as f:
            rows = list(csv.reader(f))
        self.assertEqual(len(rows), 2)
        self.assertEqual((rows[1][3], rows[1][5], rows[1][10]), ("", "", "unavailable"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
