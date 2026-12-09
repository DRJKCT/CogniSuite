# test_superficial_loss_rule.py
# Pure tests for superficial_loss.py: the 61-day window, CRA's partial-denial
# formula (checked against worked examples published by Canadian advisers),
# cent-exact allocation, and split scaling.
#
#   python -m unittest test_superficial_loss_rule -v

import unittest
from decimal import Decimal

import superficial_loss as sl

D = Decimal


class WindowTests(unittest.TestCase):
    def test_thirty_days_each_side_inclusive(self):
        self.assertEqual(sl.window("2024-03-15"), ("2024-02-14", "2024-04-14"))
        self.assertTrue(sl.in_window("2024-02-14", "2024-03-15"))
        self.assertTrue(sl.in_window("2024-04-14", "2024-03-15"))
        self.assertFalse(sl.in_window("2024-02-13", "2024-03-15"))
        self.assertFalse(sl.in_window("2024-04-15", "2024-03-15"))

    def test_the_sale_day_itself_is_inside(self):
        self.assertTrue(sl.in_window("2024-03-15", "2024-03-15"))

    def test_leap_day_and_year_ends_use_the_calendar(self):
        self.assertEqual(sl.window("2024-03-01"), ("2024-01-31", "2024-03-31"))        # 2024 has a Feb 29
        self.assertEqual(sl.window("2023-03-01"), ("2023-01-30", "2023-03-31"))
        self.assertEqual(sl.window("2024-12-20"), ("2024-11-20", "2025-01-19"))


class DeniedAmountTests(unittest.TestCase):
    def test_full_repurchase_denies_the_whole_loss(self):
        self.assertEqual(sl.denied_amount(D("1000"), D("100"), D("100"), D("100")), D("1000.00"))

    def test_published_example_1000_sold_300_bought_300_held(self):
        # loss 6000 x least(1000, 300, 300) / 1000 = 1800
        self.assertEqual(sl.denied_amount(D("6000"), D("1000"), D("300"), D("300")), D("1800.00"))

    def test_published_example_only_the_remaining_shares_count(self):
        # sold 75 of 100 at a 1000 loss, 25 still held: one third denied
        self.assertEqual(sl.denied_amount(D("1000"), D("75"), D("100"), D("25")), D("333.33"))

    def test_published_example_fewer_held_at_the_end_than_sold(self):
        # loss 1000 on 50 shares, 20 left at the end: 20/50 x 1000
        self.assertEqual(sl.denied_amount(D("1000"), D("50"), D("50"), D("20")), D("400.00"))

    def test_published_example_enough_held_denies_everything(self):
        self.assertEqual(sl.denied_amount(D("1000"), D("50"), D("50"), D("70")), D("1000.00"))

    def test_the_smallest_of_the_three_governs(self):
        self.assertEqual(sl.denied_amount(D("1000"), D("100"), D("40"), D("90")), D("400.00"))     # P
        self.assertEqual(sl.denied_amount(D("1000"), D("100"), D("90"), D("40")), D("400.00"))     # B
        self.assertEqual(sl.denied_amount(D("1000"), D("40"), D("90"), D("90")), D("1000.00"))     # S

    def test_nothing_bought_or_nothing_left_means_nothing_denied(self):
        self.assertEqual(sl.denied_amount(D("1000"), D("100"), D("0"), D("100")), D("0"))
        self.assertEqual(sl.denied_amount(D("1000"), D("100"), D("100"), D("0")), D("0"))

    def test_no_loss_or_no_units_sold(self):
        self.assertEqual(sl.denied_amount(D("0"), D("100"), D("100"), D("100")), D("0"))
        self.assertEqual(sl.denied_amount(D("-5"), D("100"), D("100"), D("100")), D("0"))
        self.assertEqual(sl.denied_amount(D("1000"), D("0"), D("100"), D("100")), D("0"))

    def test_rounds_to_the_cent_and_never_exceeds_the_loss(self):
        self.assertEqual(sl.denied_amount(D("100"), D("3"), D("1"), D("1")), D("33.33"))
        self.assertEqual(sl.denied_amount(D("100"), D("3"), D("2"), D("2")), D("66.67"))
        self.assertLessEqual(sl.denied_amount(D("0.01"), D("3"), D("3"), D("3")), D("0.01"))

    def test_fractional_units(self):
        self.assertEqual(sl.denied_amount(D("500"), D("2.5"), D("1.25"), D("1.25")), D("250.00"))


class AllocateTests(unittest.TestCase):
    def test_shares_add_up_exactly(self):
        shares = sl.allocate(D("100.00"), {"a": D("1"), "b": D("1"), "c": D("1")})
        self.assertEqual(sum(shares.values()), D("100.00"))
        self.assertEqual(sorted(shares.values()), [D("33.33"), D("33.33"), D("33.34")])

    def test_each_share_is_within_a_cent_of_its_true_value(self):
        weights = {"a": D("7"), "b": D("11"), "c": D("13")}
        amount = D("1234.57")
        shares = sl.allocate(amount, weights)
        self.assertEqual(sum(shares.values()), amount)
        for key, weight in weights.items():
            self.assertLessEqual(abs(shares[key] - amount * weight / D("31")), D("0.01"))

    def test_zero_and_negative_weights_get_nothing(self):
        self.assertEqual(sl.allocate(D("50"), {"a": D("0"), "b": D("2"), "c": D("-1")}), {"b": D("50")})

    def test_nothing_to_allocate_or_nobody_to_give_it_to(self):
        self.assertEqual(sl.allocate(D("0"), {"a": D("1")}), {})
        self.assertEqual(sl.allocate(D("50"), {}), {})
        self.assertEqual(sl.allocate(D("50"), {"a": D("0")}), {})

    def test_mixed_key_types_are_ordered_deterministically(self):
        weights = {("holding", 2): D("1"), ("affiliated", None): D("1"), ("holding", 1): D("2")}
        first = sl.allocate(D("100"), weights)
        self.assertEqual(first, sl.allocate(D("100"), dict(reversed(list(weights.items())))))
        self.assertEqual(sum(first.values()), D("100"))


class SplitFactorTests(unittest.TestCase):
    SPLITS = [("2024-03-10", D("2")), ("2024-06-01", D("3"))]

    def test_only_splits_after_the_start_and_up_to_the_end_count(self):
        self.assertEqual(sl.split_factor(self.SPLITS, "2024-01-01", "2024-03-09"), D(1))
        self.assertEqual(sl.split_factor(self.SPLITS, "2024-01-01", "2024-03-10"), D(2))
        self.assertEqual(sl.split_factor(self.SPLITS, "2024-01-01", "2024-12-31"), D(6))
        self.assertEqual(sl.split_factor(self.SPLITS, "2024-03-10", "2024-12-31"), D(3))     # bought on the split day: post-split
        self.assertEqual(sl.split_factor(self.SPLITS, "2024-06-01", "2024-12-31"), D(1))

    def test_no_splits(self):
        self.assertEqual(sl.split_factor([], "2024-01-01", "2024-12-31"), D(1))

    def test_a_reverse_split(self):
        self.assertEqual(sl.split_factor([("2024-03-10", D("0.1"))], "2024-01-01", "2024-12-31"), D("0.1"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
