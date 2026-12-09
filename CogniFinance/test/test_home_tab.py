import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
import sys, types
from decimal import Decimal as D
from PyQt6.QtWidgets import QApplication, QVBoxLayout, QLabel, QWidget
app = QApplication([])
import budget_summary as bs; bs.STATE_OVERSPENT = "overspent"
import ledger, home_data, simple_home_tab as sht
from simple_home_tab import SimpleHomeTab, _fmt_native

def ok(r, l): assert r[0], f"{l}: {r[1]}"
p = "/tmp/sh.db"; os.path.exists(p) and os.remove(p)
g = ledger.GeneralLedger(p, "00" * 32); ok(g.set_base_currency("CAD"), "base")
ok(g.record_transaction("2026-01-02", "pay", [("Checking Account", "5000", "0"), ("Salary Income", "0", "5000")]), "pay")
ok(g.create_account("USD Savings", "Asset", currency="USD"), "usd")
ok(g.create_account("JPY Cash", "Asset", currency="JPY"), "jpy")
ok(g.set_fx_rate("2026-01-01", "USD", "CAD", "1.30"), "r"); ok(g.set_fx_rate("2026-01-01", "JPY", "CAD", "0.0091"), "r2")
ok(g.transfer_funds("2026-01-05", "to usd", "Checking Account", "USD Savings", "1300", to_amount="1000"), "t")
ok(g.transfer_funds("2026-01-06", "to jpy", "Checking Account", "JPY Cash", "91", to_amount="10000"), "t2")
ok(g.post_simple_transaction("2026-01-07", "usd coffee", "USD Savings", "Groceries", "10"), "c")

assert _fmt_native(D("1000"), "JPY") == "1,000 JPY" and _fmt_native(D("-10"), "USD", signed=True) == "-10.00 USD" and _fmt_native(D("1.5"), "KWD", True) == "+1.500 KWD"

class Fake:  # just what the two fill methods touch
    pass
f = Fake(); f._theme = {"negative": "#a00", "accent": "#0a0", "muted": "#888"}
f.accounts_layout = QVBoxLayout(); f.accounts_layout.addWidget(QLabel("header"))
f.recent_layout = QVBoxLayout(); f.recent_layout.addWidget(QLabel("header"))

def texts(layout):
    out = []
    def walk(item):
        w = item.widget()
        if w is not None and isinstance(w, QLabel): out.append(w.text())
        l = item.layout()
        if l is not None:
            for i in range(l.count()): walk(l.itemAt(i))
    for i in range(layout.count()): walk(layout.itemAt(i))
    return out

signed = lambda gl, tx: next(l.dr for l in tx.lines if l.dr > 0) * (-1 if any(gl.accounts[l.account_name].account_type == "Expense" for l in tx.lines) else 1)
data = home_data.build_home_data.__wrapped__ if False else None
rows, total = home_data.everyday_accounts(g, 10)
fake_data = types.SimpleNamespace(accounts=rows, accounts_total=total, recent=home_data._recent(g, signed, 10))
SimpleHomeTab._fill_accounts(f, fake_data)
acc = texts(f.accounts_layout)
assert "USD Savings" in acc and "990.00 USD" in acc and "$1,287.00" in acc, acc          # native primary, base muted beside it
assert "10,000 JPY" in acc and "$91.00" in acc, acc                                       # JPY: no decimals
assert "$3,609.00" in acc, acc                                                            # base account unchanged (5000-1300-91)
SimpleHomeTab._fill_recent(f, fake_data)
rec = texts(f.recent_layout)
assert "-10.00 USD" in rec and "usd coffee" in rec, rec                                   # foreign activity in native currency
assert "+$5,000.00" in rec, rec                                                           # base activity unchanged
print("HOME TAB TESTS PASSED")
