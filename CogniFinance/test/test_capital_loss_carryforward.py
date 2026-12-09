# test_capital_loss_carryforward.py
# End to end: investment engine -> sheltered exclusion -> tax_calculator ->
# capital-loss carry-forward.
#
# tax_calculator already carries losses forward generically (a bucket
# declares `carryforward_in`; a layer declares `carryforwards`). These tests
# pin down that it behaves as the Canadian capital-loss rule needs when fed
# by the investment engine: a net loss carries out, carried-in losses reduce
# later gains and never go below zero, and -- the point of the feed -- gains
# inside a TFSA/RRSP can't hide a taxable loss.
#
# The template set below is a minimal stand-in for what tax_parser resolves,
# so these check the calculator's behaviour, not any particular template file.
#
#   python -m unittest test_capital_loss_carryforward -v

import sys
import types
import unittest
from decimal import Decimal, ROUND_HALF_UP
from types import SimpleNamespace

from test_investment_multi_account import Base
from test_sheltered_tax_feed import LedgerView, AGGREGATE
import investment_tax_feed as feed
from investment_engine import (
    InvestmentEngine, DEFAULT_INVESTMENT_ACCOUNT, REALIZED_GAINS_ACCOUNT, REALIZED_LOSSES_ACCOUNT,
)

D = Decimal


def _import_calculator():
    """The real TaxCalculator (leaf modules stubbed only if they can't be imported)."""
    import tax_test_support
    tax_test_support.ensure_leaf_modules()
    try:
        from tax_calculator import TaxCalculator
        return TaxCalculator
    except ImportError:
        return None


TaxCalculator = _import_calculator()


def template_set(inclusion_rate="0.5"):
    return SimpleNamespace(
        layers=[{
            "jurisdiction": {"level": "national"}, "template_id": "test",
            "brackets": [{"threshold": 0, "rate": "0.15"}],
            "carryforwards": [{"name": "net_capital_loss", "source": "negative_bucket", "bucket": "capital_gains"}],
        }],
        all_buckets={"capital_gains": {"primitive": "inclusion_rate", "rate": inclusion_rate,
                                       "carryforward_in": "net_capital_loss"}},
        all_adjustments=[], all_credits=[], all_levies=[], currency="CAD", rounding=None, tax_period=None,
    )


def compute(capital_gains, carried_in=None, inclusion_rate="0.5"):
    profile = {"user_inputs": {}, "skipped_inputs": []}
    if carried_in is not None:
        profile["user_inputs"]["net_capital_loss"] = {"value": str(carried_in)}
    return TaxCalculator(template_set(inclusion_rate), profile, {"capital_gains": D(capital_gains)}).compute()


@unittest.skipIf(TaxCalculator is None, "tax_calculator not importable")
class CalculatorCarryforwardTests(unittest.TestCase):
    def test_carried_in_losses_reduce_the_gain_before_the_inclusion_rate(self):
        result = compute("1000", carried_in="400")
        self.assertEqual(result["breakdown"]["buckets"]["capital_gains"]["taxable"], D("300.00"))   # (1000-400) x 50%
        self.assertEqual(result["income_tax_owed"], D("45.00"))
        self.assertEqual(result["carryforwards"], {"net_capital_loss": D("0.00")})

    def test_carried_losses_never_push_taxable_gains_below_zero_and_the_rest_keeps_carrying(self):
        result = compute("200", carried_in="400")
        self.assertEqual(result["breakdown"]["buckets"]["capital_gains"]["taxable"], D("0.00"))
        self.assertEqual(result["income_tax_owed"], D("0.00"))
        self.assertEqual(result["carryforwards"], {"net_capital_loss": D("200.00")})

    def test_a_loss_year_carries_the_loss_out_on_top_of_what_was_carried_in(self):
        result = compute("-500", carried_in="400")
        self.assertEqual(result["income_tax_owed"], D("0.00"))
        self.assertEqual(result["carryforwards"], {"net_capital_loss": D("900.00")})
        self.assertTrue(any("negative amount" in w for w in result["breakdown"]["warnings"]))

    def test_the_loss_is_tracked_gross_so_a_changed_inclusion_rate_is_handled_automatically(self):
        # A 400 loss offsets 400 of gain at whatever rate applies in the year it is used.
        for rate, expected_tax in (("0.5", D("45.00")), ("0.6667", D("60.00"))):
            result = compute("1000", carried_in="400", inclusion_rate=rate)
            self.assertEqual(result["income_tax_owed"], (D("600") * D(rate) * D("0.15")).quantize(D("0.01"), rounding=ROUND_HALF_UP))

    def test_no_carry_in_means_none_applied_and_nothing_blocks(self):
        result = compute("1000")
        self.assertEqual(result["breakdown"]["buckets"]["capital_gains"]["taxable"], D("500.00"))
        self.assertEqual(result["carryforwards"], {"net_capital_loss": D("0.00")})


@unittest.skipIf(TaxCalculator is None or AGGREGATE is None, "tax_calculator or ledger.py not available")
class EngineToCarryforwardTests(Base):
    PERIOD = ("2024-01-01", "2024-12-31")
    CATEGORY_MAP = {"capital_gains": [REALIZED_GAINS_ACCOUNT, {"account": REALIZED_LOSSES_ACCOUNT, "sign": -1}]}

    def setUp(self):
        super().setUp()
        self.eng = InvestmentEngine(self.gl)
        self.assertTrue(self.eng.add_investment_account("TFSA", "sheltered")[0])
        for acct in (None, "TFSA"):
            name = self.eng.default_ledger_account_name("AAPL", acct)
            self.assertTrue(self.eng.add_holding("AAPL", name, "Investment — Equities", investment_account=acct)[0])

    def trade(self, acct, buy_price, sell_price, date="2024-06-01"):
        acct = acct or DEFAULT_INVESTMENT_ACCOUNT
        self.assertTrue(self.eng.buy("AAPL", "2024-01-10", D(10), D(buy_price), "Cash", investment_account=acct)[0])
        self.assertTrue(self.eng.sell("AAPL", date, D(10), D(sell_price), "Cash", investment_account=acct)[0])

    def bucket(self):
        raw = LedgerView(self.gl).aggregate(*self.PERIOD, self.CATEGORY_MAP)
        adjusted, notes = feed.exclude_sheltered(self.gl, raw, self.CATEGORY_MAP, *self.PERIOD)
        return raw["capital_gains"], adjusted["capital_gains"], notes

    def run_year(self, aggregate, carried_in=None):
        profile = {"user_inputs": {}, "skipped_inputs": []}
        if carried_in is not None:
            profile["user_inputs"]["net_capital_loss"] = {"value": str(carried_in)}
        return TaxCalculator(template_set(), profile, {"capital_gains": aggregate}).compute()

    def test_a_tfsa_gain_cannot_hide_a_taxable_loss(self):
        self.trade(None, "100", "70")        # taxable loss  -300
        self.trade("TFSA", "100", "150")     # sheltered gain +500
        raw, adjusted, notes = self.bucket()
        self.assertEqual(raw, D("200.00"))            # the ledger alone would net them to a +200 gain
        self.assertEqual(adjusted, D("-300.00"))      # what is actually reportable
        result = self.run_year(adjusted)
        self.assertEqual(result["carryforwards"], {"net_capital_loss": D("300.00")})
        self.assertTrue(notes)

    def test_without_the_correction_the_loss_would_have_been_lost(self):
        self.trade(None, "100", "70")
        self.trade("TFSA", "100", "150")
        raw, _adjusted, _ = self.bucket()
        self.assertEqual(self.run_year(raw)["carryforwards"], {"net_capital_loss": D("0.00")})   # the bug the feed prevents

    def test_a_tfsa_loss_is_not_a_usable_capital_loss(self):
        self.trade(None, "100", "130")       # taxable gain +300
        self.trade("TFSA", "100", "60")      # sheltered loss -400: not claimable
        _raw, adjusted, _ = self.bucket()
        self.assertEqual(adjusted, D("300.00"))
        result = self.run_year(adjusted)
        self.assertEqual(result["breakdown"]["buckets"]["capital_gains"]["taxable"], D("150.00"))
        self.assertEqual(result["carryforwards"], {"net_capital_loss": D("0.00")})

    def test_a_carried_loss_is_used_against_next_years_taxable_gain_only(self):
        self.trade(None, "100", "70")                                         # 2024: taxable loss 300
        _raw, adjusted_2024, _ = self.bucket()
        carried = self.run_year(adjusted_2024)["carryforwards"]["net_capital_loss"]
        self.assertEqual(carried, D("300.00"))
        # 2025: taxable gain 1000, plus a sheltered gain that must not matter
        T = DEFAULT_INVESTMENT_ACCOUNT
        self.assertTrue(self.eng.buy("AAPL", "2025-01-10", D(10), D(100), "Cash", investment_account=T)[0])
        self.assertTrue(self.eng.sell("AAPL", "2025-06-01", D(10), D(200), "Cash", investment_account=T)[0])
        self.assertTrue(self.eng.buy("AAPL", "2025-01-10", D(10), D(100), "Cash", investment_account="TFSA")[0])
        self.assertTrue(self.eng.sell("AAPL", "2025-06-01", D(10), D(300), "Cash", investment_account="TFSA")[0])
        period = ("2025-01-01", "2025-12-31")
        raw = LedgerView(self.gl).aggregate(*period, self.CATEGORY_MAP)
        adjusted, _ = feed.exclude_sheltered(self.gl, raw, self.CATEGORY_MAP, *period)
        self.assertEqual((raw["capital_gains"], adjusted["capital_gains"]), (D("3000.00"), D("1000.00")))
        result = self.run_year(adjusted["capital_gains"], carried_in=carried)
        self.assertEqual(result["breakdown"]["buckets"]["capital_gains"]["taxable"], D("350.00"))   # (1000-300) x 50%
        self.assertEqual(result["carryforwards"], {"net_capital_loss": D("0.00")})


if __name__ == "__main__":
    unittest.main(verbosity=2)
