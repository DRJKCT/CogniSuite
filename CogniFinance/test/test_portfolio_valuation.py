# test_portfolio_valuation.py
# Tests for Step 6: price currency on positions, price-with-date lookups,
# and portfolio_valuation.value_holdings (market value / unrealized P&L).
# Reuses FakeGL / helpers from test_investment_multi_account.py.
#
#   python -m unittest test_portfolio_valuation -v

import unittest
from collections import namedtuple
from decimal import Decimal

from test_investment_multi_account import Base, scalar
import portfolio_valuation as pv
import price_history
import schema_migrations
from investment_engine import (
    InvestmentEngine, DEFAULT_INVESTMENT_ACCOUNT, INVESTMENT_MIGRATIONS, SCHEMA_MODULE,
)

D = Decimal
AS_OF = "2024-06-03"


class ValBase(Base):
    def setUp(self):
        super().setUp()
        self.eng = InvestmentEngine(self.gl)
        self.add("AAPL")

    def add(self, symbol, acct=None, **kw):
        name = self.eng.default_ledger_account_name(symbol, acct)
        ok, msg = self.eng.add_holding(symbol, name, "Investment — Equities", investment_account=acct, **kw)
        self.assertTrue(ok, msg)

    def buy(self, symbol, qty, price, date="2024-01-10", acct=None):
        ok, msg = self.eng.buy(symbol, date, D(qty), D(price), "Cash", investment_account=acct)
        self.assertTrue(ok, msg)

    def price(self, symbol, date, price, source="t"):
        price_history.record_price(self.gl, symbol, date, D(price), source)

    def value(self, as_of=AS_OF, **kw):
        return pv.value_holdings(self.gl, self.eng.get_holdings_summary(), as_of=as_of, **kw)

    def row(self, result, symbol, acct=DEFAULT_INVESTMENT_ACCOUNT):
        return [r for r in result["rows"] if r["symbol"] == symbol and r["investment_account"] == acct][0]


class ValuationTests(ValBase):
    def test_basic_market_value_and_unrealized(self):
        self.buy("AAPL", "10", "100")
        self.price("AAPL", "2024-06-01", "125.50")
        result = self.value()
        r = self.row(result, "AAPL")
        self.assertEqual((r["status"], r["price"], r["price_date"], r["fx_rate"]),
                         (pv.OK, D("125.50"), "2024-06-01", D(1)))
        self.assertEqual((r["market_value"], r["unrealized_gain"], r["unrealized_pct"]),
                         (D("1255.00"), D("255.00"), D("25.50")))
        self.assertEqual((r["stale_days"], r["stale"]), (2, False))
        t = result["totals"]
        self.assertEqual((t["valued_count"], t["unvalued_count"], t["cost_basis"], t["market_value"],
                          t["unrealized_gain"], t["unrealized_pct"], t["as_of"]),
                         (1, 0, D("1000.00"), D("1255.00"), D("255.00"), D("25.50"), AS_OF))

    def test_a_holding_with_no_price_is_not_valued_as_zero(self):
        self.add("MSFT")
        self.buy("AAPL", "10", "100")
        self.buy("MSFT", "5", "200")
        self.price("AAPL", "2024-06-01", "110")
        result = self.value()
        r = self.row(result, "MSFT")
        self.assertEqual((r["status"], r["market_value"], r["unrealized_gain"], r["price"]),
                         (pv.NO_PRICE, None, None, None))
        t = result["totals"]
        self.assertEqual((t["valued_count"], t["unvalued_count"]), (1, 1))
        self.assertEqual(t["market_value"], D("1100.00"))                  # MSFT is neither zeroed in nor subtracted
        self.assertEqual((t["cost_basis"], t["unvalued_cost_basis"]), (D("1000.00"), D("1000.00")))

    def test_a_closed_position_is_zero_and_never_unpriced(self):
        self.buy("AAPL", "10", "100")
        self.assertTrue(self.eng.sell("AAPL", "2024-05-01", D("10"), D("120"), "Cash")[0])
        result = self.value()
        r = self.row(result, "AAPL")
        self.assertEqual((r["status"], r["market_value"], r["unrealized_gain"]), (pv.CLOSED, D("0"), D("0")))
        t = result["totals"]
        self.assertEqual((t["closed_count"], t["unvalued_count"], t["valued_count"]), (1, 0, 0))
        self.assertIsNone(t["unrealized_pct"])

    def test_an_old_price_is_used_but_flagged_stale(self):
        self.buy("AAPL", "10", "100")
        self.price("AAPL", "2024-05-24", "110")
        r = self.row(self.value(), "AAPL")
        self.assertEqual((r["status"], r["stale_days"], r["stale"]), (pv.OK, 10, True))
        r = self.row(self.value(stale_after_days=14), "AAPL")
        self.assertFalse(r["stale"])

    def test_price_is_the_latest_on_or_before_the_valuation_date(self):
        self.buy("AAPL", "10", "100")
        self.price("AAPL", "2024-06-01", "110")
        self.price("AAPL", "2024-07-01", "150")
        self.assertEqual(self.row(self.value(as_of="2024-06-15"), "AAPL")["price"], D("110"))
        self.assertEqual(self.row(self.value(as_of="2024-07-02"), "AAPL")["price"], D("150"))
        self.assertEqual(self.row(self.value(as_of="2024-05-01"), "AAPL")["status"], pv.NO_PRICE)

    def test_foreign_quoted_price_is_converted_to_base(self):
        self.add("SHOP", price_currency="usd")
        self.buy("SHOP", "10", "100")                                        # cost 1000 base
        self.price("SHOP", "2024-06-01", "100")                              # 100 USD
        r = self.row(self.value(), "SHOP")
        self.assertEqual((r["price_currency"], r["fx_rate"], r["market_value"], r["unrealized_gain"]),
                         ("USD", D("1.35"), D("1350.00"), D("350.00")))

    def test_foreign_price_without_a_rate_is_shown_but_not_totalled(self):
        self.add("SAP", price_currency="EUR")
        self.buy("SAP", "10", "100")
        self.price("SAP", "2024-06-01", "100")
        result = self.value()
        r = self.row(result, "SAP")
        self.assertEqual((r["status"], r["price"], r["fx_rate"], r["market_value"]), (pv.NO_FX_RATE, D("100"), None, None))
        self.assertEqual((result["totals"]["valued_count"], result["totals"]["unvalued_count"]), (0, 1))

    def test_same_symbol_in_two_accounts_shares_one_price(self):
        self.assertTrue(self.eng.add_investment_account("TFSA", "sheltered")[0])
        self.add("AAPL", acct="TFSA")
        self.buy("AAPL", "10", "100", acct=DEFAULT_INVESTMENT_ACCOUNT)
        self.buy("AAPL", "4", "80", acct="TFSA")
        self.price("AAPL", "2024-06-01", "125")
        result = self.value()
        self.assertEqual(self.row(result, "AAPL")["market_value"], D("1250.00"))
        self.assertEqual(self.row(result, "AAPL", "TFSA")["market_value"], D("500.00"))
        self.assertEqual(result["totals"]["market_value"], D("1750.00"))
        self.assertEqual(result["totals"]["cost_basis"], D("1320.00"))

    def test_percentage_is_none_when_cost_is_zero(self):
        self.buy("AAPL", "10", "1")
        self.assertTrue(self.eng.record_return_of_capital("AAPL", "2024-05-01", D("100"), "Cash")[0])  # basis -> 0
        self.price("AAPL", "2024-06-01", "5")
        r = self.row(self.value(), "AAPL")
        self.assertEqual((r["market_value"], r["unrealized_gain"], r["unrealized_pct"]), (D("50.00"), D("50.00"), None))

    def test_rows_are_rounded_and_totals_are_the_sum_of_the_rounded_rows(self):
        self.add("MSFT")
        self.buy("AAPL", "3", "10")
        self.buy("MSFT", "3", "10")
        self.price("AAPL", "2024-06-01", "33.335")                           # 100.005 -> 100.01
        self.price("MSFT", "2024-06-01", "33.335")
        result = self.value()
        self.assertEqual(self.row(result, "AAPL")["market_value"], D("100.01"))
        self.assertEqual(result["totals"]["market_value"], D("200.02"))

    def test_symbol_key_and_price_lookup_make_it_reusable(self):
        Point = namedtuple("Point", "date price")
        rows = [{"asset": "BTC", "wallet": "Cold", "quantity_held": D("0.5"), "total_cost_basis": D("10000.00")}]
        result = pv.value_holdings(self.gl, rows, as_of=AS_OF, symbol_key="asset",
                                   price_lookup=lambda sym, when: Point("2024-06-02", D("80000")) if sym == "BTC" else None)
        r = result["rows"][0]
        self.assertEqual((r["market_value"], r["unrealized_gain"], r["unrealized_pct"]),
                         (D("40000.00"), D("30000.00"), D("300.00")))

    def test_valuing_never_touches_the_books(self):
        self.buy("AAPL", "10", "100")
        self.price("AAPL", "2024-06-01", "125")
        before = scalar(self.gl, "SELECT COUNT(*) FROM sql_transactions"), self.gl.balance("Investment: AAPL")
        self.value()
        self.assertEqual((scalar(self.gl, "SELECT COUNT(*) FROM sql_transactions"),
                          self.gl.balance("Investment: AAPL")), before)

    def test_empty_summary(self):
        result = pv.value_holdings(self.gl, [], as_of=AS_OF)
        self.assertEqual((result["rows"], result["totals"]["valued_count"], result["totals"]["unrealized_pct"]),
                         ([], 0, None))


class PriceCurrencyEngineTests(ValBase):
    def test_add_holding_normalises_and_validates(self):
        self.add("SHOP", price_currency=" usd ")
        self.assertEqual(self.eng.get_holding("SHOP").price_currency, "USD")
        self.add("TD", price_currency="cad")                                 # the base currency is stored as "none"
        self.assertIsNone(self.eng.get_holding("TD").price_currency)
        for bad in ("US", "USDX", "12$"):
            ok, msg = self.eng.add_holding("BAD", "Investment: BAD", "Investment — Equities", price_currency=bad)
            self.assertFalse(ok, bad)
            self.assertIn("3-letter", msg)
        self.assertNotIn("Investment: BAD", self.gl.accounts)                # nothing half-created

    def test_set_price_currency(self):
        ok, msg = self.eng.set_price_currency("AAPL", "usd")
        self.assertTrue(ok, msg)
        self.assertEqual(self.eng.get_holding("AAPL").price_currency, "USD")
        self.assertEqual([r["price_currency"] for r in self.eng.get_holdings_summary()], ["USD"])
        ok, msg = self.eng.set_price_currency("AAPL", "")                    # blank puts it back to base
        self.assertTrue(ok, msg)
        self.assertIsNone(self.eng.get_holding("AAPL").price_currency)
        self.assertFalse(self.eng.set_price_currency("AAPL", "dollars")[0])
        self.assertFalse(self.eng.set_price_currency("NOPE", "USD")[0])

    def test_ambiguous_symbol_needs_an_account(self):
        self.assertTrue(self.eng.add_investment_account("TFSA", "sheltered")[0])
        self.add("AAPL", acct="TFSA")
        ok, msg = self.eng.set_price_currency("AAPL", "USD")
        self.assertFalse(ok)
        self.assertIn("more than one account", msg)
        self.assertTrue(self.eng.set_price_currency("AAPL", "USD", investment_account="TFSA")[0])
        self.assertIsNone(self.eng.get_holding("AAPL", DEFAULT_INVESTMENT_ACCOUNT).price_currency)

    def test_changing_the_currency_changes_only_valuation(self):
        self.buy("AAPL", "10", "100")
        before = (self.eng.get_open_lots("AAPL")[0].cost_basis_per_unit, self.gl.balance("Investment: AAPL"))
        self.eng.set_price_currency("AAPL", "USD")
        self.assertEqual((self.eng.get_open_lots("AAPL")[0].cost_basis_per_unit,
                          self.gl.balance("Investment: AAPL")), before)

    def test_v5_database_upgrades_to_v6_with_a_backup_and_existing_positions_stay_in_base(self):
        self.buy("AAPL", "10", "100")
        conn, cur = self.gl._connect()
        cur.execute("UPDATE sql_module_schema_version SET version = 5 WHERE module = ?", (SCHEMA_MODULE,))
        conn.commit()
        conn.close()
        self.assertEqual(self.backups(), [])
        eng = InvestmentEngine(self.gl)                                      # re-runs v6; the column already exists
        self.assertEqual(len(self.backups()), 1)
        conn, cur = self.gl._connect()
        self.assertEqual(schema_migrations.get_version(cur, SCHEMA_MODULE), INVESTMENT_MIGRATIONS[-1].version)
        conn.close()
        self.assertIsNone(eng.get_holding("AAPL").price_currency)


class PricePointTests(ValBase):
    def test_latest_price_point_carries_its_date(self):
        self.assertIsNone(price_history.get_latest_price_point(self.gl, "AAPL"))
        self.price("AAPL", "2024-06-01", "110")
        self.price("AAPL", "2024-05-01", "90")
        p = price_history.get_latest_price_point(self.gl, "aapl")
        self.assertEqual((p.symbol, p.date, p.price), ("AAPL", "2024-06-01", D("110")))

    def test_price_point_on_or_before_a_date(self):
        self.price("AAPL", "2024-06-01", "110")
        self.price("AAPL", "2024-07-01", "150")
        self.assertEqual(price_history.get_price_point_on(self.gl, "AAPL", "2024-06-30").price, D("110"))
        self.assertIsNone(price_history.get_price_point_on(self.gl, "AAPL", "2024-05-31"))

    def test_same_day_prices_from_two_sources_pick_the_most_recently_stored(self):
        self.price("AAPL", "2024-06-01", "110", source="csv")
        self.price("AAPL", "2024-06-01", "111", source="fetch")
        self.assertEqual(price_history.get_latest_price_point(self.gl, "AAPL").price, D("111"))
        self.assertEqual(price_history.get_price_point_on(self.gl, "AAPL", "2024-06-01").price, D("111"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
