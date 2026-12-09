import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"
from decimal import Decimal as D
from PyQt6.QtWidgets import QApplication, QMessageBox, QLabel, QDialog
from PyQt6.QtCore import QDate
app = QApplication([])
import ledger
from transaction_dialogs import AddTransactionDialog, EditTransactionDialog
from currency import FxInfo

def ok(r, l): assert r[0], f"{l}: {r[1]}"
warns = []
QMessageBox.warning = staticmethod(lambda *a, **k: warns.append(a[2]))

def fresh(path, base="CAD"):
    os.path.exists(path) and os.remove(path)
    g = ledger.GeneralLedger(path, "00" * 32); ok(g.set_base_currency(base), "base"); return g

def set_row(dlg, row, account=None, dr=None, cr=None):
    t = dlg.lines_table
    if account is not None:
        combo = t.cellWidget(row, dlg.COL_ACCOUNT); combo.setCurrentIndex(combo.findData(account))
    if dr is not None: t.item(row, dlg.COL_DEBIT).setText(dr)
    if cr is not None: t.item(row, dlg.COL_CREDIT).setText(cr)

# ------------------------------------------------------------------ 1. base-only ledger: unchanged
g = fresh("/tmp/d1.db")
d = AddTransactionDialog(g)
assert d.lines_table.isColumnHidden(d.COL_CCY) and d.lines_table.isColumnHidden(d.COL_RATE)
set_row(d, 0, "Checking Account", dr="25.50"); set_row(d, 1, "Groceries", cr="25.50")
assert d.totals_label.text() == "Total Debit: 25.50    Total Credit: 25.50", d.totals_label.text()
d.validate_and_accept()
date, desc, lines = d.get_data()
assert lines == [("Checking Account", "25.50", "0.00"), ("Groceries", "0.00", "25.50")], lines
ok(g.record_transaction(date, "base", lines), "post base")
print("1. base-only: columns hidden, totals text and lines shape unchanged")

# ------------------------------------------------------------------ 2. foreign line: table rate, posts to ledger
ok(g.create_account("USD Savings", "Asset", currency="USD"), "usd")
ok(g.set_fx_rate("2026-01-01", "USD", "CAD", "1.30"), "r1"); ok(g.set_fx_rate("2026-03-01", "USD", "CAD", "1.40"), "r2")
d = AddTransactionDialog(g); d.dlg_date.setDate(QDate(2026, 1, 15))
assert not d.lines_table.isColumnHidden(d.COL_RATE)
set_row(d, 0, "USD Savings", dr="1000"); set_row(d, 1, "Checking Account", cr="1300.00")
assert d.lines_table.item(0, d.COL_CCY).text() == "USD" and d.lines_table.item(0, d.COL_RATE).text() == "1.300000000000"
from PyQt6.QtCore import Qt
EDITABLE = Qt.ItemFlag.ItemIsEditable
assert d.lines_table.item(1, d.COL_RATE).text() == "" and not (d.lines_table.item(1, d.COL_RATE).flags() & EDITABLE)  # base row: no rate
assert d.lines_table.item(0, d.COL_RATE).flags() & EDITABLE                                                          # foreign row: editable
assert "Total Debit: 1300.00    Total Credit: 1300.00" in d.totals_label.text() and "(in CAD)" in d.totals_label.text()
d.dlg_desc.setText("deposit"); d.validate_and_accept()
date, desc, lines = d.get_data()
fx = lines[0][3]
assert (lines[0][:3], fx.currency, fx.native, fx.rate, fx.rate_date, fx.rate_source) == (("USD Savings", "1300.00", "0.00"), "USD", D("1000.00"), D("1.3"), "2026-01-01", "manual"), lines[0]
assert lines[1] == ("Checking Account", "0.00", "1300.00")
ok(g.record_transaction(date, desc, lines), "post usd")
assert g.accounts["USD Savings"].get_native_balance() == D("1000.00") and g.accounts["USD Savings"].get_balance() == D("1300.00")
print("2. add: foreign row uses table rate, totals in base, posts native + rate")

# ------------------------------------------------------------------ 3. missing rate refused; manual rate marked manual
d = AddTransactionDialog(g); d.dlg_date.setDate(QDate(2025, 6, 1))     # before any rate
set_row(d, 0, "USD Savings", dr="10"); set_row(d, 1, "Groceries", cr="13.00")
assert d.lines_table.item(0, d.COL_RATE).text() == "" and "enter a rate" in d.totals_label.text()
d.validate_and_accept(); assert d.get_data() is None and "enter an exchange rate" in warns[-1]
d.lines_table.item(0, d.COL_RATE).setText("1.25")
set_row(d, 1, cr="12.50"); d.validate_and_accept()
fx = d.get_data()[2][0][3]; assert (fx.rate, fx.rate_date, fx.rate_source) == (D("1.25"), "2025-06-01", "manual")
print("3. add: missing rate blocks save; typed rate recorded as manual on the transaction date")

# ------------------------------------------------------------------ 4. date change moves unedited auto rates only
d = AddTransactionDialog(g); d.dlg_date.setDate(QDate(2026, 1, 15))
set_row(d, 0, "USD Savings", dr="100"); set_row(d, 1, "Checking Account", cr="130")
assert d.lines_table.item(0, d.COL_RATE).text().startswith("1.3")
d.dlg_date.setDate(QDate(2026, 3, 10)); assert d.lines_table.item(0, d.COL_RATE).text().startswith("1.4")
d.lines_table.item(0, d.COL_RATE).setText("1.55"); d.dlg_date.setDate(QDate(2026, 1, 20))
assert d.lines_table.item(0, d.COL_RATE).text() == "1.55"            # hand-typed rate sticks
print("4. add: unedited rates follow the date, typed rates stay")

# ------------------------------------------------------------------ 5. edit: description-only change keeps rate, date, source, amounts exactly
tx = [t for t in g.transactions if t.description == "deposit"][0]
fx_line = [l for l in tx.lines if l.fx][0]
e = EditTransactionDialog(g, tx)
r = [i for i in range(e.lines_table.rowCount()) if e.lines_table.cellWidget(i, e.COL_ACCOUNT).currentData() == "USD Savings"][0]
assert e.lines_table.item(r, e.COL_DEBIT).text() == "1000.00" and e.lines_table.item(r, e.COL_CCY).text() == "USD"
e.dlg_desc.setText("deposit (fixed)"); e.validate_and_accept()
nd, nm, new_lines = e.get_data()
ok(g.edit_transaction(tx.id, nd, nm, new_lines, reason="typo"), "edit")
new_tx = [t for t in g.transactions if t.description == "deposit (fixed)"][0]
nl = [l for l in new_tx.lines if l.fx][0]
assert (nl.fx.native, nl.fx.rate, nl.fx.rate_date, nl.fx.rate_source, nl.dr) == (fx_line.fx.native, fx_line.fx.rate, fx_line.fx.rate_date, fx_line.fx.rate_source, fx_line.dr)
assert g.accounts["USD Savings"].get_native_balance() == D("1000.00")
# amount change: native 600 at the same rate, other leg follows
e = EditTransactionDialog(g, new_tx)
r = [i for i in range(e.lines_table.rowCount()) if e.lines_table.cellWidget(i, e.COL_ACCOUNT).currentData() == "USD Savings"][0]
o = 1 - r
e.lines_table.item(r, e.COL_DEBIT).setText("600"); e.lines_table.item(o, e.COL_CREDIT).setText("780.00"); e.validate_and_accept()
ok(g.edit_transaction(new_tx.id, *e.get_data()[:2], e.get_data()[2]), "edit amount")
assert g.accounts["USD Savings"].get_native_balance() == D("600.00") and g.accounts["USD Savings"].get_balance() == D("780.00")
print("5. edit: untouched rate preserved exactly; amount edits rebalance in base")

# ------------------------------------------------------------------ 6. unbalanced in base is caught by the ledger
d = AddTransactionDialog(g); d.dlg_date.setDate(QDate(2026, 1, 15))
set_row(d, 0, "USD Savings", dr="100"); set_row(d, 1, "Checking Account", cr="125")
d.validate_and_accept(); res = g.record_transaction(*d.get_data())
assert not res[0] and "out of balance" in res[1].lower()
print("6. imbalance in base reported by the ledger")

# ------------------------------------------------------------------ 7. Simple Mode dialog: foreign tx read-only, base tx editable
import money_edit_dialog as med
fx_tx = [t for t in g.transactions if any(l.fx for l in t.lines)][0]
m = med.MoneyEditDialog(g, fx_tx)
texts = " | ".join(l.text() for l in m.findChildren(QLabel))
assert m.kind == "complex" and m.foreign and "USD" in texts and "at 1.3" in texts and "foreign-currency account" in texts, texts
base_tx = [t for t in g.transactions if t.description == "base"][0]
assert med.MoneyEditDialog(g, base_tx).kind == "simple"
print("7. Simple Mode: foreign transaction shown read-only with native amount and rate")
print("ALL DIALOG TESTS PASSED")
