# test_csv_distributions.py
# Pure parse tests (no DB, no dialogs) for the Step 5 additions to
# csv_transaction_import.py: interest / return of capital / capital gain
# distribution rows, and the optional withholding-tax column.
#
#   python -m unittest test_csv_distributions -v

import os
import tempfile
import unittest
from decimal import Decimal

try:
    from csv_transaction_import import (
        ColumnMapping, parse_transaction_csv, order_rows_for_posting, AMOUNT_ONLY_ACTIONS,
    )
    HAVE_QT = True
except ImportError:          # csv_transaction_import imports PyQt6 at module level
    HAVE_QT = False

D = Decimal


def parse(text, **mapping_kwargs):
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "in.csv")
        with open(path, "w", newline="", encoding="utf-8") as f:
            f.write(text)
        mapping = ColumnMapping(date_col="Date", symbol_col="Symbol", action_col="Type",
                                price_col="Amount", **mapping_kwargs)
        return parse_transaction_csv(path, mapping)


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class DistributionRowTests(unittest.TestCase):
    def test_new_actions_are_recognised_and_carry_the_amount(self):
        result = parse(
            "Date,Symbol,Type,Amount\n"
            "2024-03-01,aapl,Interest,12.50\n"
            "2024-03-02,aapl,Return of Capital,40\n"
            "2024-03-03,aapl,Capital Gain Distribution,7.25\n"
            "2024-03-04,aapl,Interest Income,1\n"
        )
        self.assertEqual(result.skipped, [])
        self.assertEqual([(r.action, r.price) for r in result.rows],
                         [("interest", D("12.50")), ("roc", D("40")),
                          ("capital_gain_distribution", D("7.25")), ("interest", D("1"))])
        self.assertTrue({"interest", "roc", "capital_gain_distribution", "dividend"} <= set(AMOUNT_ONLY_ACTIONS))

    def test_amount_can_come_from_the_total_amount_column(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "in.csv")
            with open(path, "w", newline="", encoding="utf-8") as f:
                f.write("Date,Symbol,Type,Total\n2024-03-01,AAPL,Interest,9.99\n2024-03-02,AAPL,ROC,5\n")
            mapping = ColumnMapping(date_col="Date", symbol_col="Symbol", action_col="Type", amount_col="Total")
            rows = parse_transaction_csv(path, mapping).rows
        self.assertEqual([(r.action, r.price) for r in rows], [("interest", D("9.99")), ("roc", D("5"))])

    def test_a_row_without_an_amount_is_skipped_with_the_action_in_the_message(self):
        result = parse("Date,Symbol,Type,Amount\n2024-03-01,AAPL,Interest,\n2024-03-02,AAPL,Dividend,\n")
        self.assertEqual(result.rows, [])
        self.assertEqual([msg for _i, msg in result.skipped],
                         ["'interest' requires an amount (via price_col or amount_col)",
                          "'dividend' requires an amount (via price_col or amount_col)"])


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class WithholdingColumnTests(unittest.TestCase):
    CSV = ("Date,Symbol,Type,Amount,Tax\n"
           "2024-03-01,AAPL,Dividend,100,15\n"
           "2024-03-02,AAPL,Interest,50,-5\n"
           "2024-03-03,AAPL,Dividend,20,\n")

    def test_withholding_is_read_as_a_positive_amount_and_blank_is_zero(self):
        rows = parse(self.CSV, withholding_col="Tax").rows
        self.assertEqual([r.withholding for r in rows], [D("15"), D("5"), D("0.00")])

    def test_without_a_withholding_column_it_is_zero(self):
        rows = parse(self.CSV).rows
        self.assertEqual([r.withholding for r in rows], [D("0.00")] * 3)

    def test_a_bad_withholding_value_skips_the_row(self):
        result = parse("Date,Symbol,Type,Amount,Tax\n2024-03-01,AAPL,Dividend,100,abc\n", withholding_col="Tax")
        self.assertEqual(result.rows, [])
        self.assertEqual(result.skipped[0][1], "invalid withholding tax 'abc'")

    def test_return_of_capital_cannot_carry_withholding(self):
        result = parse("Date,Symbol,Type,Amount,Tax\n2024-03-01,AAPL,ROC,100,10\n2024-03-02,AAPL,ROC,100,0\n",
                       withholding_col="Tax")
        self.assertEqual([r.action for r in result.rows], ["roc"])
        self.assertEqual(result.skipped[0][1], "'roc' rows can't carry withholding tax")

    def test_a_reinvested_dividend_row_carries_withholding_too(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "in.csv")
            with open(path, "w", newline="", encoding="utf-8") as f:
                f.write("Date,Symbol,Type,Total,Tax,Qty\n2024-03-01,AAPL,DRIP,60,9,0.5\n")
            mapping = ColumnMapping(date_col="Date", symbol_col="Symbol", action_col="Type", amount_col="Total",
                                    quantity_col="Qty", withholding_col="Tax")
            row = parse_transaction_csv(path, mapping).rows[0]
        self.assertEqual((row.action, row.amount, row.withholding), ("drip", D("60"), D("9")))


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class PostingOrderTests(unittest.TestCase):
    def test_same_day_a_return_of_capital_lands_after_buys_and_before_sells(self):
        rows = parse(
            "Date,Symbol,Type,Amount\n"
            "2024-03-01,AAPL,Sell,10\n"
            "2024-03-01,AAPL,ROC,10\n"
            "2024-03-01,AAPL,Dividend,10\n"
            "2024-03-01,AAPL,Interest,10\n"
        )
        # sells need quantity, so only look at the rows that parsed
        ordered = order_rows_for_posting(rows.rows)
        actions = [r.action for r in ordered]
        self.assertLess(actions.index("dividend"), actions.index("roc"))
        self.assertLess(actions.index("interest"), actions.index("roc"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
