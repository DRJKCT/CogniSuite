# test_lot_matcher_average.py
# Pure tests (no DB, no Qt) for lot_matcher.pool_lots / consume_average
# (the building blocks of the ACB method) and select_lots (the starting
# point offered by the specific-lot picker).
#
#   python -m unittest test_lot_matcher_average -v

import unittest
from decimal import Decimal

from lot_matcher import (
    Lot, LotMatcherError, POOL_LOT_ID, consume_average, consume_specific_lots, pool_lots, select_lots,
)

D = Decimal


def lots():
    return [
        Lot("1", "2024-01-05", D("100"), D("10")),
        Lot("2", "2024-02-05", D("50"), D("13")),
    ]


class PoolLotsTests(unittest.TestCase):
    def test_weighted_average_and_quantity(self):
        pool = pool_lots(lots())
        self.assertEqual(pool.quantity, D("150"))
        self.assertEqual(pool.cost_basis_per_unit, D("11"))      # (1000 + 650) / 150
        self.assertEqual(pool.id, POOL_LOT_ID)

    def test_date_is_the_most_recent_contribution_regardless_of_order(self):
        self.assertEqual(pool_lots(list(reversed(lots()))).date_acquired, "2024-02-05")

    def test_total_cost_is_preserved_even_when_the_unit_cost_is_inexact(self):
        parts = [Lot("a", "2024-01-01", D("3"), D("33.33")), Lot("b", "2024-01-02", D("7"), D("41.17")),
                 Lot("c", "2024-01-03", D("11"), D("17.77"))]
        pool = pool_lots(parts)
        exact = sum(l.quantity * l.cost_basis_per_unit for l in parts)
        self.assertEqual((pool.quantity * pool.cost_basis_per_unit).quantize(D("0.0000001")),
                         exact.quantize(D("0.0000001")))

    def test_nothing_to_pool(self):
        self.assertIsNone(pool_lots([]))
        self.assertIsNone(pool_lots([Lot("z", "2024-01-01", D("0"), D("5"))]))

    def test_inputs_are_not_mutated(self):
        original = lots()
        pool_lots(original)
        self.assertEqual([(l.id, l.quantity, l.cost_basis_per_unit) for l in original],
                         [("1", D("100"), D("10")), ("2", D("50"), D("13"))])


class ConsumeAverageTests(unittest.TestCase):
    def test_partial_sale_uses_the_average_and_leaves_one_pooled_lot(self):
        result = consume_average(lots(), D("60"), D("15"))
        self.assertEqual(len(result.consumptions), 1)
        c = result.consumptions[0]
        self.assertEqual((c.quantity, c.cost_basis_per_unit, c.cost_basis, c.proceeds, c.realized_gain),
                         (D("60"), D("11"), D("660"), D("900"), D("240")))
        self.assertEqual([(l.quantity, l.cost_basis_per_unit) for l in result.remaining_lots], [(D("90"), D("11"))])

    def test_selling_never_changes_the_average(self):
        first = consume_average(lots(), D("37"), D("20"))
        second = consume_average(first.remaining_lots, D("11"), D("20"))
        self.assertEqual(second.consumptions[0].cost_basis_per_unit, D("11"))

    def test_selling_everything_leaves_nothing(self):
        result = consume_average(lots(), D("150"), D("12"))
        self.assertEqual(result.remaining_lots, [])
        self.assertEqual(result.total_cost_basis, D("1650"))
        self.assertEqual(result.total_realized_gain, D("150") * D("12") - D("1650"))

    def test_works_on_a_single_pooled_lot_too(self):
        result = consume_average([Lot("p", "2024-03-01", D("20"), D("5"))], D("5"), D("6"))
        self.assertEqual(result.consumptions[0].realized_gain, D("5"))

    def test_fractional_units(self):
        result = consume_average([Lot("p", "2024-03-01", D("2.5"), D("100"))], D("0.75"), D("120"))
        self.assertEqual(result.consumptions[0].cost_basis, D("75"))
        self.assertEqual(result.remaining_lots[0].quantity, D("1.75"))

    def test_errors(self):
        with self.assertRaises(LotMatcherError):
            consume_average(lots(), D("151"), D("1"))
        with self.assertRaises(LotMatcherError):
            consume_average(lots(), D("0"), D("1"))
        with self.assertRaises(LotMatcherError):
            consume_average([], D("1"), D("1"))

    def test_inputs_are_not_mutated(self):
        original = lots()
        consume_average(original, D("60"), D("15"))
        self.assertEqual([(l.quantity, l.cost_basis_per_unit) for l in original],
                         [(D("100"), D("10")), (D("50"), D("13"))])



class SelectLotsTests(unittest.TestCase):
    def three(self):
        return [
            Lot("10", "2024-01-10", D("10"), D("100")),
            Lot("9", "2024-02-10", D("10"), D("200")),
            Lot("11", "2024-03-10", D("5"), D("150")),
        ]

    def test_fifo_takes_oldest_first(self):
        self.assertEqual(select_lots(self.three(), D("12"), "fifo"), [("10", D("10")), ("9", D("2"))])

    def test_lifo_takes_newest_first(self):
        self.assertEqual(select_lots(self.three(), D("12"), "lifo"), [("9", D("7")), ("11", D("5"))])

    def test_hifo_takes_highest_cost_first(self):
        self.assertEqual(select_lots(self.three(), D("12"), "hifo"), [("9", D("10")), ("11", D("2"))])

    def test_hifo_ties_go_to_the_older_lot(self):
        tied = [Lot("2", "2024-02-01", D("5"), D("100")), Lot("1", "2024-01-01", D("5"), D("100"))]
        self.assertEqual(select_lots(tied, D("5"), "hifo"), [("1", D("5"))])

    def test_same_date_ties_compare_ids_numerically(self):
        same_day = [Lot("10", "2024-01-01", D("5"), D("1")), Lot("9", "2024-01-01", D("5"), D("1"))]
        self.assertEqual(select_lots(same_day, D("5"), "fifo"), [("9", D("5"))])

    def test_result_follows_the_callers_lot_order(self):
        result = select_lots(self.three(), D("25"), "fifo")
        self.assertEqual([lot_id for lot_id, _ in result], ["10", "9", "11"])

    def test_exact_total_and_it_feeds_consume_specific_lots(self):
        lots_ = self.three()
        for order in ("fifo", "lifo", "hifo"):
            picked = select_lots(lots_, D("12.5"), order)
            self.assertEqual(sum(q for _id, q in picked), D("12.5"))
            result = consume_specific_lots(lots_, picked, D("1"))
            self.assertEqual(sum(c.quantity for c in result.consumptions), D("12.5"))

    def test_errors_and_no_mutation(self):
        lots_ = self.three()
        with self.assertRaises(LotMatcherError):
            select_lots(lots_, D("26"))
        with self.assertRaises(LotMatcherError):
            select_lots(lots_, D("0"))
        with self.assertRaises(LotMatcherError):
            select_lots(lots_, D("1"), "random")
        self.assertEqual([l.quantity for l in lots_], [D("10"), D("10"), D("5")])


if __name__ == "__main__":
    unittest.main(verbosity=2)
