# test_superficial_tax_pipeline.py
# End to end: a superficial loss must not reduce capital gains (or create a
# carried-forward loss) in the tax calculation -- while pending, once it has
# been added to a replacement's cost base, and when the replacement sits in a
# sheltered account. Uses the ledger's real aggregate_by_category and, when
# available, the real templates and calculator.
#
#   python -m unittest test_superficial_tax_pipeline -v

import os
import shutil
import tempfile
import unittest
from decimal import Decimal

from test_investment_multi_account import Base
from test_sheltered_tax_feed import LedgerView, AGGREGATE
import investment_tax_feed as feed
from investment_engine import (
    InvestmentEngine, DEFAULT_INVESTMENT_ACCOUNT, REALIZED_GAINS_ACCOUNT, REALIZED_LOSSES_ACCOUNT,
)
from test_capital_gains_template import REAL, MODULE_FILE, FEDERAL_FILE

D = Decimal
T = DEFAULT_INVESTMENT_ACCOUNT
PERIOD = ("2024-01-01", "2024-12-31")
CATEGORY_MAP = {"capital_gains": [REALIZED_GAINS_ACCOUNT, {"account": REALIZED_LOSSES_ACCOUNT, "sign": -1}]}


@unittest.skipIf(AGGREGATE is None, "no ledger.py available")
class SuperficialLossTaxTests(Base):
    def setUp(self):
        super().setUp()
        self.eng = InvestmentEngine(self.gl)
        self.assertTrue(self.eng.add_investment_account("TFSA", "sheltered")[0])
        for symbol, acct in (("AAPL", None), ("AAPL", "TFSA"), ("KO", None)):
            name = self.eng.default_ledger_account_name(symbol, acct)
            self.assertTrue(self.eng.add_holding(symbol, name, "Investment — Equities", investment_account=acct)[0])
        # an ordinary taxable gain of 500 on another security
        self.assertTrue(self.eng.buy("KO", "2024-02-01", D(10), D(100), "Cash", investment_account=T)[0])
        self.assertTrue(self.eng.sell("KO", "2024-05-01", D(10), D(150), "Cash", investment_account=T)[0])
        # a 1000 loss on AAPL, bought back within the window
        self.assertTrue(self.eng.buy("AAPL", "2024-01-02", D(100), D(50), "Cash", investment_account=T)[0])
        self.assertTrue(self.eng.sell("AAPL", "2024-03-01", D(100), D(40), "Cash", investment_account=T)[0])

    def rebuy(self, acct):
        self.assertTrue(self.eng.buy("AAPL", "2024-03-10", D(100), D(40), "Cash", investment_account=acct)[0])

    def bucket(self, period=PERIOD):
        raw = LedgerView(self.gl).aggregate(*period, CATEGORY_MAP)
        adjusted, notes = feed.exclude_sheltered(self.gl, raw, CATEGORY_MAP, *period)
        return raw["capital_gains"], adjusted["capital_gains"], notes

    def test_a_loss_that_is_not_superficial_counts_in_full(self):
        raw, adjusted, notes = self.bucket()
        self.assertEqual((raw, adjusted, notes), (D("-500.00"), D("-500.00"), []))      # 500 gain - 1000 loss

    def test_a_pending_superficial_loss_is_left_out(self):
        self.rebuy(T)
        raw, adjusted, notes = self.bucket()
        self.assertEqual((raw, adjusted), (D("-500.00"), D("500.00")))                  # only the 500 gain remains
        self.assertTrue(any("'capital_gains'" in n and "superficial" in n for n in notes), notes)

    def test_adding_it_to_the_cost_base_changes_the_ledger_but_not_the_reportable_figure(self):
        self.rebuy(T)
        _raw, before, _ = self.bucket()
        [r] = self.eng.analyze_superficial_losses()
        self.assertTrue(self.eng.apply_superficial_loss(r["realized_id"])[0])
        raw, after, notes = self.bucket()
        self.assertEqual((raw, after, before), (D("500.00"), D("500.00"), D("500.00")))  # reversed in the ledger itself
        self.assertEqual(notes, [])                                                       # nothing left to exclude

    def test_a_denial_caused_by_a_sheltered_purchase_stays_excluded_for_good(self):
        self.rebuy("TFSA")
        [r] = self.eng.analyze_superficial_losses()
        self.assertFalse(self.eng.apply_superficial_loss(r["realized_id"])[0])
        raw, adjusted, _ = self.bucket()
        self.assertEqual((raw, adjusted), (D("-500.00"), D("500.00")))

    def test_undoing_the_replacement_purchase_restores_the_loss(self):
        self.rebuy(T)
        self.assertTrue(self.eng.void_last_transaction("AAPL", investment_account=T)[0])
        _raw, adjusted, notes = self.bucket()
        self.assertEqual((adjusted, notes), (D("-500.00"), []))

    def test_the_deferred_loss_is_claimed_when_the_replacement_is_finally_sold(self):
        self.rebuy(T)
        [r] = self.eng.analyze_superficial_losses()
        self.assertTrue(self.eng.apply_superficial_loss(r["realized_id"])[0])
        self.assertTrue(self.eng.sell("AAPL", "2024-09-01", D(100), D(45), "Cash", investment_account=T)[0])
        raw, adjusted, _ = self.bucket()
        self.assertEqual((raw, adjusted), (D("0.00"), D("0.00")))    # 500 gain (KO) - 500 loss on the replacement (4500 vs cost 5000)


@unittest.skipIf(REAL is None or AGGREGATE is None, "tax modules or ledger.py not available")
class CarryforwardTests(SuperficialLossTaxTests):
    @classmethod
    def setUpClass(cls):
        tax_parser, tax_calculator, _tax_profile = REAL
        cls.calc = tax_calculator
        cls.tmp_tpl = tempfile.mkdtemp()
        shipped = os.path.join(cls.tmp_tpl, "shipped")
        os.makedirs(shipped)
        for path in (MODULE_FILE, FEDERAL_FILE):
            shutil.copy(path, shipped)
        loader = tax_parser.TaxTemplateLoader(shipped, os.path.join(cls.tmp_tpl, "user"), shipped_manifest={})
        cls.ts = loader.load_layers(["canada_federal"], ["canada_capital_gains"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp_tpl, ignore_errors=True)

    def run_year(self, aggregate):
        return self.calc.TaxCalculator(self.ts, {"user_inputs": {}, "skipped_inputs": []},
                                       {"capital_gains": aggregate}).compute()

    def test_a_superficial_loss_does_not_become_a_carried_forward_net_capital_loss(self):
        # 500 of gains and a 1000 loss: without the rule the year ends 500 negative and carries a loss forward
        self.rebuy(T)
        raw, adjusted, _ = self.bucket()
        self.assertEqual(self.run_year(raw)["carryforwards"], {"net_capital_loss": D("500.00")})        # the mistake
        result = self.run_year(adjusted)
        self.assertEqual(result["carryforwards"], {"net_capital_loss": D("0.00")})
        self.assertEqual(result["breakdown"]["buckets"]["capital_gains"]["taxable"], D("250.00"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
