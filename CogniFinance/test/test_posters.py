import os, tempfile
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from decimal import Decimal as D
from PyQt6.QtWidgets import QApplication
app = QApplication([])
import ledger
from investment_engine import InvestmentEngine
from crypto_engine import CryptoEngine
import csv_transaction_import as csvi
from csv_posters import make_investment_poster, make_crypto_poster

def ok(r, l): assert r[0], f"{l}: {r[1]}"
def run_import(path, mapping, poster):
    th = csvi.TransactionCSVImportThread(path, mapping, poster); out = {}
    th.finished_signal.connect(lambda n, r: out.update(n=n, r=r)); th.error_signal.connect(lambda m: out.update(err=m))
    th.run(); assert "err" not in out, out; return out

p = "/tmp/pst.db"; os.path.exists(p) and os.remove(p)
g = ledger.GeneralLedger(p, "00" * 32); ok(g.set_base_currency("CAD"), "base")
ie, ce = InvestmentEngine(g), CryptoEngine(g)
ok(g.create_account("USD Brokerage", "Asset", currency="USD"), "usd")
ok(g.record_transaction("2026-01-01", "fund", [("Checking Account", "30000", "0"), ("Salary Income", "0", "30000")]), "fund")
ok(g.set_fx_rate("2026-01-01", "USD", "CAD", "1.30"), "r1"); ok(g.set_fx_rate("2026-03-01", "USD", "CAD", "1.40"), "r2")
ok(g.transfer_funds("2026-01-02", "to usd", "Checking Account", "USD Brokerage", "13000", to_amount="10000"), "fund usd")

tmp = tempfile.mkdtemp()
mapping = csvi.ColumnMapping(date_col="Date", symbol_col="Symbol", action_col="Type", quantity_col="Quantity",
        price_col="Price", fee_col="Fee", amount_col="Amount", currency_col="Currency", fx_rate_col="Rate", ratio_col="Ratio")

# ------------------------------------------------------------------ investments
inv = os.path.join(tmp, "inv.csv")
open(inv, "w").write("""Date,Symbol,Type,Quantity,Price,Fee,Amount,Currency,Rate,Ratio
2026-01-10,AAPL,buy,10,100,5,,USD,,
2026-01-11,SHOP,buy,5,50,0,,,,
2026-01-12,AAPL,buy,1,100,0,,USD,1.50,
2026-01-15,SHOP,split,,,,,,,2:1
2026-03-05,AAPL,sell,10,120,5,,USD,,
2026-03-06,AAPL,dividend,,,,50,USD,,
2026-03-07,AAPL,drip,0.3,,,40,USD,,
2026-03-09,SAP,buy,2,150,1,,EUR,,
2026-03-10,AAPL,buy,1,10,0,,,1.30,
2026-03-11,AAPL,buy,1,10,0,,CAD,,
""")
poster = make_investment_poster(ie, "Checking Account", cash_accounts_by_currency={"usd": "USD Brokerage"},
                                default_report_line="Investment — Equities")
out = run_import(inv, mapping, poster)
errs = out["r"]["errors"]
assert out["n"] == 8 and len(errs) == 2, (out["n"], errs)
assert any("no EUR cash account" in e for e in errs) and any("without a currency" in e for e in errs), errs

assert g.accounts["USD Brokerage"].get_native_balance() == D("10140.00"), g.accounts["USD Brokerage"].get_native_balance()
lots = {l.date_acquired: l for l in ie.get_open_lots("AAPL")}
assert lots["2026-01-12"].cost_basis_per_unit == D("150.00")                     # explicit row rate 1.50
assert lots["2026-03-07"].quantity == D("0.3") and (lots["2026-03-07"].cost_basis_per_unit * D("0.3")).quantize(D("0.01")) == D("56.00")
rg = ie.get_realized_gains()[-1]
assert (rg["cost_basis"], rg["proceeds"], rg["realized_gain"]) == (D("1306.50"), D("1673.00"), D("366.50")), rg  # table rates 1.30 / 1.40
assert g.accounts["Dividend Income — Investments"].get_balance() == D("70.00") + D("56.00")
assert ie.get_quantity_held("SHOP") == D("10")                                    # 5 shares, 2:1 split
shop = ie.get_open_lots("SHOP")[0]; assert shop.cost_basis_per_unit * 10 == D("250.00")   # CAD buy via default cash, no conversion
assert ie.get_holding("SAP") is None                                              # refused row created nothing
print("1. investment poster: currency routing, table/explicit rates, DRIP, split, refusals")

# unknown symbol with no default report line is refused, not guessed
strict = make_investment_poster(ie, "Checking Account")
assert run_import(inv.replace("inv", "inv"), mapping, strict)["r"]["errors"], "expected errors"
one = os.path.join(tmp, "one.csv"); open(one, "w").write("Date,Symbol,Type,Quantity,Price,Fee,Amount,Currency,Rate,Ratio\n2026-04-01,NEW,buy,1,10,0,,,,\n")
assert "No holding for NEW" in run_import(one, mapping, strict)["r"]["errors"][0]
print("2. missing holding refused without a default report line")

# ------------------------------------------------------------------ crypto
ok(ce.add_wallet("Exch"), "w1"); ok(ce.add_wallet("Cold"), "w2")
cry = os.path.join(tmp, "cry.csv")
open(cry, "w").write("""Date,Symbol,Type,Quantity,Price,Fee,Amount,Currency,Rate,Ratio
2026-01-15,ETH,buy,2,2000,0,,USD,,
2026-03-10,ETH,sell,1,2500,0,,USD,,
2026-03-11,ETH,staking,0.01,2500,0,,USD,,
2026-03-12,ETH,send,0.5,,0,,,,
2026-03-13,ETH,buy,1,100,0,,GBP,,
""")
cposter = make_crypto_poster(ce, "Checking Account", "Exch", cash_accounts_by_currency={"USD": "USD Brokerage"},
                             counter_wallet="Cold", default_report_line="Crypto — Held")
out = run_import(cry, mapping, cposter)
assert out["n"] == 4 and len(out["r"]["errors"]) == 1 and "no GBP cash account" in out["r"]["errors"][0], out
cg = ce.get_realized_gains()[-1]
assert (cg["cost_basis"], cg["proceeds"], cg["realized_gain"]) == (D("2600.00"), D("3500.00"), D("900.00")), cg
assert g.accounts["Staking Income — Crypto"].get_balance() == D("35.00")
assert ce.get_open_lots("ETH", "Cold") and sum(l.quantity for l in ce.get_open_lots("ETH", "Cold")) == D("0.5")
print("3. crypto poster: buy/sell/staking in USD, transfer between wallets, unknown currency refused")

# ------------------------------------------------------------------ books
dr = sum(a.get_balance() for a in g.accounts.values() if a.NORMAL_BALANCES[a.account_type] == "DR")
cr = sum(a.get_balance() for a in g.accounts.values() if a.NORMAL_BALANCES[a.account_type] == "CR")
assert dr == cr, (dr, cr)
print("ALL POSTER TESTS PASSED")
