# test_capital_gains_template.py
# Tests for tax_templates/canada_capital_gains.json against the REAL
# tax_parser, tax_calculator, tax_profile and canada_federal.json: the module
# validates and loads, a net loss carries forward under the name the federal
# template declares, carried-in losses are applied against later gains, and a
# whole year-to-year cycle works from engine data through the profile store.
#
# Finds the templates in a tax_templates/ folder next to this file (the app's
# own layout). Skipped if they aren't there.
#
#   python -m unittest test_capital_gains_template -v

import copy
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from decimal import Decimal, ROUND_HALF_UP

from test_investment_multi_account import Base
from test_sheltered_tax_feed import LedgerView, AGGREGATE
import investment_tax_feed as feed
from investment_engine import (
    InvestmentEngine, DEFAULT_INVESTMENT_ACCOUNT, REALIZED_GAINS_ACCOUNT, REALIZED_LOSSES_ACCOUNT,
)

D = Decimal
HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_DIR = os.path.join(HERE, "tax_templates")
MODULE_FILE = os.path.join(TEMPLATE_DIR, "canada_capital_gains.json")
FEDERAL_FILE = os.path.join(TEMPLATE_DIR, "canada_federal.json")


def _import_real_modules():
    """The app's tax modules (leaf modules stubbed only if they can't be imported)."""
    if not (os.path.exists(MODULE_FILE) and os.path.exists(FEDERAL_FILE)):
        return None
    import tax_test_support
    tax_test_support.ensure_leaf_modules()
    try:
        import tax_parser, tax_calculator, tax_profile
        return tax_parser, tax_calculator, tax_profile
    except ImportError:
        return None


REAL = _import_real_modules()
if REAL:
    tax_parser, tax_calculator, tax_profile = REAL


def read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


@unittest.skipIf(REAL is None, "tax templates / tax modules not available")
class TemplateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.shipped = os.path.join(self.tmp, "shipped")
        os.makedirs(self.shipped)
        for path in (MODULE_FILE, FEDERAL_FILE):
            shutil.copy(path, self.shipped)

    def loader(self):
        return tax_parser.TaxTemplateLoader(self.shipped, os.path.join(self.tmp, "user"), shipped_manifest={})

    def test_the_module_validates_against_the_current_schema(self):
        data = read(MODULE_FILE)
        tax_parser.validate_schema(data)
        self.assertEqual((data["template_type"], data["template_id"], data["valid_from"]),
                         ("income_module", "canada_capital_gains", 2026))

    def test_it_is_the_module_the_federal_template_expects_and_accepts_it(self):
        federal = read(FEDERAL_FILE)
        self.assertIn("canada_capital_gains", federal["module_compatibility"])
        upgraded = tax_parser.upgrade_template(federal)
        self.assertTrue(tax_parser.module_accepted_by_bases([upgraded], read(MODULE_FILE)))

    def test_the_bucket_uses_the_carryforward_the_federal_template_declares(self):
        ts = self.loader().load_layers(["canada_federal"], ["canada_capital_gains"])
        bucket = ts.all_buckets["capital_gains"]
        declared = [c for layer in ts.layers for c in layer.get("carryforwards", [])]
        self.assertEqual([(c["name"], c["source"], c["bucket"]) for c in declared],
                         [("net_capital_loss", "negative_bucket", "capital_gains")])
        self.assertEqual((bucket["primitive"], bucket["carryforward_in"]), ("inclusion_rate", "net_capital_loss"))
        self.assertEqual(D(str(bucket["rate"])), D("0.5"))

    def test_the_loader_refuses_a_module_whose_carryforward_the_base_does_not_declare(self):
        broken = read(MODULE_FILE)
        broken["buckets"]["capital_gains"]["carryforward_in"] = "net_capital_losses"      # not declared by any base
        with open(os.path.join(self.shipped, "canada_capital_gains.json"), "w", encoding="utf-8") as f:
            json.dump(broken, f)
        with self.assertRaises(tax_parser.TemplateValidationError):
            self.loader().load_layers(["canada_federal"], ["canada_capital_gains"])

    def test_the_schema_rejects_the_usual_mistakes(self):
        for mutate in (
            lambda d: d.pop("valid_from"),
            lambda d: d.update(surprise=1),
            lambda d: d["buckets"]["capital_gains"].update(primitive="no_such_primitive"),
            lambda d: d["buckets"]["capital_gains"].update(carryforward_in=""),
            lambda d: d.update(buckets={}),
        ):
            data = copy.deepcopy(read(MODULE_FILE))
            mutate(data)
            with self.assertRaises(tax_parser.TemplateValidationError):
                tax_parser.validate_schema(data)


@unittest.skipIf(REAL is None, "tax templates / tax modules not available")
class CalculationTests(unittest.TestCase):
    """The real federal template + the real module, through the real calculator."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        shipped = os.path.join(cls.tmp, "shipped")
        os.makedirs(shipped)
        for path in (MODULE_FILE, FEDERAL_FILE):
            shutil.copy(path, shipped)
        loader = tax_parser.TaxTemplateLoader(shipped, os.path.join(cls.tmp, "user"), shipped_manifest={})
        cls.ts = loader.load_layers(["canada_federal"], ["canada_capital_gains"])
        federal = tax_parser.upgrade_template(read(FEDERAL_FILE))
        cls.brackets = [(D(str(b["threshold"])), D(str(b["rate"]))) for b in federal["brackets"]]
        credit = federal["credits"][0]
        cls.credit = D(str(credit["amount"])) * D(str(credit["rate"]))

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def expected_tax(self, taxable):
        """Independent bracket arithmetic from the federal file's own numbers."""
        tax = D("0")
        for i, (threshold, rate) in enumerate(self.brackets):
            upper = self.brackets[i + 1][0] if i + 1 < len(self.brackets) else None
            if taxable > threshold:
                top = taxable if upper is None else min(taxable, upper)
                tax += (top - threshold) * rate
        return tax

    def run_year(self, gain, carried_in=None, source=None):
        entry = None if carried_in is None else {"value": str(carried_in)}
        if entry and source:
            entry["source"] = source
        profile = {"user_inputs": {"net_capital_loss": entry} if entry else {}, "skipped_inputs": []}
        return tax_calculator.TaxCalculator(self.ts, profile, {"capital_gains": D(gain)}).compute()

    def test_half_of_a_net_gain_is_taxable_and_nothing_carries(self):
        result = self.run_year("100000")
        self.assertEqual(result["breakdown"]["buckets"]["capital_gains"]["taxable"], D("50000.00"))
        self.assertEqual(result["income_tax_owed"], self.expected_tax(D("50000")).quantize(D("0.01"), ROUND_HALF_UP))
        self.assertEqual(result["carryforwards"], {"net_capital_loss": D("0.00")})

    def test_a_carried_in_loss_is_applied_before_the_inclusion_rate(self):
        result = self.run_year("200000", carried_in="40000")
        bucket = result["breakdown"]["buckets"]["capital_gains"]
        self.assertEqual((bucket["raw"], bucket["carryforward_applied"], bucket["taxable"]),
                         (D("200000.00"), D("40000.00"), D("80000.00")))                  # (200000 - 40000) x 50%
        self.assertEqual(result["income_tax_owed"], self.expected_tax(D("80000")).quantize(D("0.01"), ROUND_HALF_UP))
        self.assertEqual(result["total_tax"], (self.expected_tax(D("80000")) - self.credit).quantize(D("0.01"), ROUND_HALF_UP))
        self.assertEqual(result["carryforwards"], {"net_capital_loss": D("0.00")})

    def test_an_unused_loss_keeps_carrying(self):
        result = self.run_year("5000", carried_in="12000")
        self.assertEqual(result["breakdown"]["buckets"]["capital_gains"]["taxable"], D("0.00"))
        self.assertEqual(result["total_tax"], D("0.00"))
        self.assertEqual(result["carryforwards"], {"net_capital_loss": D("7000.00")})

    def test_a_net_loss_year_carries_the_loss_out_on_top_of_what_came_in(self):
        result = self.run_year("-50000", carried_in="10000")
        self.assertEqual((result["total_tax"], result["carryforwards"]), (D("0.00"), {"net_capital_loss": D("60000.00")}))
        self.assertTrue(any("negative amount" in w for w in result["breakdown"]["warnings"]))

    def test_a_loss_cannot_reduce_other_income_only_capital_gains(self):
        # Only the capital_gains bucket applies the carried loss; with no gains and no other
        # income there is nothing for it to offset and tax is zero.
        result = self.run_year("0", carried_in="10000")
        self.assertEqual((result["total_income"], result["carryforwards"]), (D("0.00"), {"net_capital_loss": D("10000.00")}))

    def test_an_opening_balance_entered_by_hand_works_like_a_saved_carryforward(self):
        by_hand = self.run_year("100000", carried_in="30000")
        saved = self.run_year("100000", carried_in="30000", source="carryforward")
        self.assertEqual(by_hand["total_tax"], saved["total_tax"])


@unittest.skipIf(REAL is None or AGGREGATE is None, "tax modules or ledger.py not available")
class FullPipelineTests(Base):
    """Engine -> sheltered exclusion -> real templates/calculator -> profile store -> next year."""
    CATEGORY_MAP = {"capital_gains": [REALIZED_GAINS_ACCOUNT, {"account": REALIZED_LOSSES_ACCOUNT, "sign": -1}]}

    @classmethod
    def setUpClass(cls):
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

    def setUp(self):
        super().setUp()
        self.eng = InvestmentEngine(self.gl)
        self.assertTrue(self.eng.add_investment_account("TFSA", "sheltered")[0])
        for acct in (None, "TFSA"):
            name = self.eng.default_ledger_account_name("AAPL", acct)
            self.assertTrue(self.eng.add_holding("AAPL", name, "Investment — Equities", investment_account=acct)[0])
        self.profiles = tax_profile.TaxProfileManager(self.gl)
        self.section = "Default"

    def trade(self, acct, buy_date, sell_date, buy_price, sell_price, qty=10):
        acct = acct or DEFAULT_INVESTMENT_ACCOUNT
        self.assertTrue(self.eng.buy("AAPL", buy_date, D(qty), D(buy_price), "Cash", investment_account=acct)[0])
        self.assertTrue(self.eng.sell("AAPL", sell_date, D(qty), D(sell_price), "Cash", investment_account=acct)[0])

    def year_bucket(self, year):
        period = (f"{year}-01-01", f"{year}-12-31")
        raw = LedgerView(self.gl).aggregate(*period, self.CATEGORY_MAP)
        adjusted, _ = feed.exclude_sheltered(self.gl, raw, self.CATEGORY_MAP, *period)
        return raw["capital_gains"], adjusted["capital_gains"]

    def compute(self, year, aggregate):
        saved = self.profiles.carryforward_inputs_for(self.section, year)
        profile = {"user_inputs": dict(saved), "skipped_inputs": []}
        return tax_calculator.TaxCalculator(self.ts, profile, {"capital_gains": aggregate}).compute()

    def test_a_taxable_loss_carries_into_the_next_year_and_a_tfsa_gain_is_ignored_throughout(self):
        # 2026: taxable loss of 3000, hidden by a 5000 TFSA gain unless sheltered activity is excluded
        self.trade(None, "2026-01-10", "2026-06-01", "1000", "700")
        self.trade("TFSA", "2026-01-10", "2026-06-01", "1000", "1500")
        raw, adjusted = self.year_bucket(2026)
        self.assertEqual((raw, adjusted), (D("2000.00"), D("-3000.00")))
        year1 = self.compute(2026, adjusted)
        self.assertEqual(year1["carryforwards"], {"net_capital_loss": D("3000.00")})
        self.assertTrue(self.profiles.save_carryforwards(self.section, 2026, year1["carryforwards"]))

        # the saved figure arrives as next year's input, exactly as the tax tab merges it
        self.assertEqual(self.profiles.carryforward_inputs_for(self.section, 2027)["net_capital_loss"]["value"], "3000.00")

        # 2027: taxable gain of 10000, plus a 15000 sheltered gain that must not matter
        self.trade(None, "2027-01-10", "2027-06-01", "100", "1100")
        self.trade("TFSA", "2027-01-10", "2027-06-01", "100", "1600")
        raw, adjusted = self.year_bucket(2027)
        self.assertEqual((raw, adjusted), (D("25000.00"), D("10000.00")))
        year2 = self.compute(2027, adjusted)
        bucket = year2["breakdown"]["buckets"]["capital_gains"]
        self.assertEqual((bucket["carryforward_applied"], bucket["taxable"]), (D("3000.00"), D("3500.00")))   # (10000 - 3000) x 50%
        self.assertEqual(year2["carryforwards"], {"net_capital_loss": D("0.00")})

    def test_without_the_feed_the_loss_would_have_vanished(self):
        self.trade(None, "2026-01-10", "2026-06-01", "1000", "700")
        self.trade("TFSA", "2026-01-10", "2026-06-01", "1000", "1500")
        raw, _adjusted = self.year_bucket(2026)
        self.assertEqual(self.compute(2026, raw)["carryforwards"], {"net_capital_loss": D("0.00")})


if __name__ == "__main__":
    unittest.main(verbosity=2)
