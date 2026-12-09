"""
transaction_dialogs.py ver 1.1
For CogniFinance ver 0.9.73
Encapsulates the Add and Edit transaction dialogs, including the
NumericDelegate and dynamic line-table management.

v1.1 -- multi-currency. In a ledger with only base-currency accounts these
dialogs look and behave exactly as before. Once any foreign-currency
account exists, two columns appear:

    Currency  read-only; the account's currency for a foreign row, blank otherwise
    Rate      editable for a foreign row: base units per 1 unit of its currency

On a foreign row the Debit/Credit amount is in THAT ACCOUNT'S currency (what
the bank statement shows); every other row stays in the base currency. The
rate is filled from the ledger's rate table (nearest rate on or before the
date) and can be overridden. The totals line converts foreign rows at their
rates, so the entry balances in base exactly as the ledger will check it.

get_data() keeps its shape. A foreign line carries its base amounts in the
debit/credit slots plus a 4th element -- an FxInfo (Add) or a 5th element
(Edit) -- which GeneralLedger.record_transaction / edit_transaction accept.
Editing a transaction without touching a foreign row's rate keeps that
rate, its date and its source exactly as originally recorded.
"""
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QFormLayout, QDateEdit, QLineEdit,
    QGroupBox, QTableWidget, QTableWidgetItem, QHeaderView,
    QPushButton, QHBoxLayout, QLabel, QMessageBox, QStyledItemDelegate,
    QDialogButtonBox
)
from PyQt6.QtCore import Qt, QDate, QTimer
from PyQt6.QtGui import QDoubleValidator
from decimal import Decimal, InvalidOperation
from datetime import datetime
from typing import Optional
from ledger import GeneralLedger
from currency import FxInfo, quantize_native, quantize_rate, to_base
from ui_helpers import create_account_combo, stretch_account_column

_ZERO = Decimal("0")


class _NumericDelegate(QStyledItemDelegate):
    """Constrains input to valid numeric values for Debit/Credit/Rate columns."""
    def __init__(self, parent=None, decimals: int = 10):
        super().__init__(parent)
        self._decimals = decimals

    def createEditor(self, parent, option, index):
        editor = QLineEdit(parent)
        validator = QDoubleValidator(parent)
        validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        validator.setDecimals(self._decimals)
        editor.setValidator(validator)
        return editor

    def setEditorData(self, editor, index):
        val = index.model().data(index, Qt.ItemDataRole.DisplayRole)
        editor.setText(str(val) if val is not None else "")

    def setModelData(self, editor, model, index):
        text = editor.text().strip()
        model.setData(index, text, Qt.ItemDataRole.EditRole)


def _dec(text) -> Optional[Decimal]:
    """Decimal from user text; '' -> 0; None if not a finite number."""
    text = (text or "").strip()
    if not text:
        return _ZERO
    try:
        d = Decimal(text)
    except (InvalidOperation, ValueError):
        return None
    return d if d.is_finite() else None


class _FxLinesMixin:
    """Foreign-currency behaviour shared by the Add and Edit dialogs.

    The host class provides: self.ledger, self.lines_table, self.dlg_date,
    self.totals_label and the column constants COL_ACCOUNT, COL_DEBIT,
    COL_CREDIT, COL_CCY, COL_RATE.
    """

    # --------------------------------------------------------------- setup

    def _fx_setup(self):
        gl = self.ledger
        self._has_foreign = any(a.currency != gl.base_currency for a in gl.accounts.values())
        self._fx_busy = False
        self.lines_table.setColumnHidden(self.COL_CCY, not self._has_foreign)
        self.lines_table.setColumnHidden(self.COL_RATE, not self._has_foreign)
        self.lines_table.itemChanged.connect(lambda *_: self._update_totals())
        self.dlg_date.dateChanged.connect(lambda *_: self._on_date_changed())

    def _date_text(self) -> str:
        return self.dlg_date.date().toString("yyyy-MM-dd")

    def _foreign_currency_of(self, account_name) -> Optional[str]:
        acc = self.ledger.accounts.get(account_name) if account_name else None
        if acc is None or acc.currency == self.ledger.base_currency:
            return None
        return acc.currency

    def _row_of(self, widget) -> int:
        for r in range(self.lines_table.rowCount()):
            if self.lines_table.cellWidget(r, self.COL_ACCOUNT) is widget:
                return r
        return -1

    # ----------------------------------------------------------- row state

    def _table_rate(self, ccy: str):
        """(rate, rate_date, source) from the ledger's rate table, or None."""
        found = self.ledger.get_fx_rate(ccy, self.ledger.base_currency, self._date_text())
        if found is None:
            return None
        return found.rate, found.rate_date, found.source + (" (inverse)" if found.inverted else "")

    def _init_row_fx(self, row: int, fx: Optional[FxInfo] = None):
        """(Re)build the Currency and Rate cells of one row from its account."""
        combo = self.lines_table.cellWidget(row, self.COL_ACCOUNT)
        ccy = self._foreign_currency_of(combo.currentData() if combo else None)
        self._fx_busy = True
        try:
            ccy_item = QTableWidgetItem(ccy or "")
            ccy_item.setFlags(ccy_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            ccy_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.lines_table.setItem(row, self.COL_CCY, ccy_item)

            rate_item = QTableWidgetItem("")
            rate_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            info = {"auto_rate": None, "rate_date": None, "source": None}
            if ccy is None:
                rate_item.setFlags(rate_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
            else:
                if fx is not None and fx.currency == ccy:
                    info = {"auto_rate": fx.rate, "rate_date": fx.rate_date, "source": fx.rate_source}
                else:
                    found = self._table_rate(ccy)
                    if found:
                        info = {"auto_rate": found[0], "rate_date": found[1], "source": found[2]}
                if info["auto_rate"] is not None:
                    rate_item.setText(format(info["auto_rate"], "f"))
                rate_item.setToolTip(f"Base units per 1 {ccy}. Amounts on this line are in {ccy}.")
            rate_item.setData(Qt.ItemDataRole.UserRole, info)
            self.lines_table.setItem(row, self.COL_RATE, rate_item)
        finally:
            self._fx_busy = False
        self._update_totals()

    def _on_account_changed(self, combo):
        row = self._row_of(combo)
        if row >= 0:
            self._init_row_fx(row)

    def _on_date_changed(self):
        """Rows still on their automatic rate follow the date; hand-edited rates stay."""
        for r in range(self.lines_table.rowCount()):
            item = self.lines_table.item(r, self.COL_RATE)
            combo = self.lines_table.cellWidget(r, self.COL_ACCOUNT)
            ccy = self._foreign_currency_of(combo.currentData() if combo else None)
            if item is None or ccy is None:
                continue
            info = item.data(Qt.ItemDataRole.UserRole) or {}
            auto = info.get("auto_rate")
            if auto is None or _dec(item.text()) != auto:
                continue                      # no automatic rate, or the user changed it
            found = self._table_rate(ccy)
            if not found:
                continue                      # nothing on file for the new date: keep what we have
            self._fx_busy = True
            try:
                item.setText(format(found[0], "f"))
                item.setData(Qt.ItemDataRole.UserRole,
                             {"auto_rate": found[0], "rate_date": found[1], "source": found[2]})
            finally:
                self._fx_busy = False
        self._update_totals()

    # ------------------------------------------------------------- reading

    def _row_values(self, r: int):
        """(account, dr_text, cr_text) for a row, as typed."""
        combo = self.lines_table.cellWidget(r, self.COL_ACCOUNT)
        dr_item = self.lines_table.item(r, self.COL_DEBIT)
        cr_item = self.lines_table.item(r, self.COL_CREDIT)
        return (combo.currentData() if combo else None,
                dr_item.text().strip() if dr_item is not None else "0",
                cr_item.text().strip() if cr_item is not None else "0")

    def _row_fx(self, r: int, account: str, dr_text: str, cr_text: str):
        """
        For a foreign row: (base_dr_text, base_cr_text, FxInfo) or (None, None, error_text).
        Returns None for a base-currency row.
        """
        ccy = self._foreign_currency_of(account)
        if ccy is None:
            return None
        dr, cr = _dec(dr_text), _dec(cr_text)
        if dr is None or cr is None:
            return None, None, f"Invalid amount on '{account}'."
        item = self.lines_table.item(r, self.COL_RATE)
        rate = _dec(item.text() if item is not None else "")
        if rate is None or rate <= _ZERO:
            return None, None, (f"'{account}' is in {ccy}: enter an exchange rate "
                                f"(no rate on file for {self._date_text()}). "
                                "Add one in the rate table, or type it in the Rate column.")
        rate = quantize_rate(rate)
        # Keep the recorded date and source if the rate is still the automatic one.
        info = (item.data(Qt.ItemDataRole.UserRole) or {}) if item is not None else {}
        if info.get("auto_rate") is not None and rate == quantize_rate(info["auto_rate"]):
            rate_date, source = info["rate_date"], info["source"] or "manual"
        else:
            rate_date, source = self._date_text(), "manual"

        if (dr > _ZERO) == (cr > _ZERO):
            # Neither or both sides filled: pass the amounts through so the ledger
            # reports the problem in its own words.
            return format(dr, "f"), format(cr, "f"), None
        native = quantize_native(dr if dr > _ZERO else cr, ccy)
        base = to_base(native, rate)
        fx = FxInfo(ccy, native, rate, rate_date, source)
        if dr > _ZERO:
            return format(base, "f"), "0.00", fx
        return "0.00", format(base, "f"), fx

    def _update_totals(self):
        total_dr = _ZERO
        total_cr = _ZERO
        missing_rate = False
        for rr in range(self.lines_table.rowCount()):
            account, dr_text, cr_text = self._row_values(rr)
            dr, cr = _dec(dr_text) or _ZERO, _dec(cr_text) or _ZERO
            if self._foreign_currency_of(account):
                item = self.lines_table.item(rr, self.COL_RATE)
                rate = _dec(item.text() if item is not None else "")
                if rate is None or rate <= _ZERO:
                    missing_rate = True
                    continue
                dr, cr = to_base(dr, rate), to_base(cr, rate)
            total_dr += dr
            total_cr += cr
        text = f"Total Debit: {format(total_dr, 'f')}    Total Credit: {format(total_cr, 'f')}"
        if self._has_foreign:
            text += f"    (in {self.ledger.base_currency})"
            if missing_rate:
                text += "    \u2014 enter a rate for each foreign-currency line"
        self.totals_label.setText(text)


class AddTransactionDialog(_FxLinesMixin, QDialog):
    COL_ACCOUNT = 0
    COL_DEBIT = 1
    COL_CREDIT = 2
    COL_CCY = 3
    COL_RATE = 4
    COL_DELETE = 5

    def __init__(self, ledger: GeneralLedger, parent=None):
        super().__init__(parent)
        self.ledger = ledger
        self.transaction_data = None
        self._setup_ui()

    def _setup_ui(self):
        self.setWindowTitle("Add Transaction")
        self.resize(700, 600)
        self.setMinimumSize(500, 400)

        dlg_layout = QVBoxLayout(self)
        form = QFormLayout()
        self.dlg_date = QDateEdit()
        self.dlg_date.setCalendarPopup(True)
        self.dlg_date.setDate(QDate.currentDate())
        self.dlg_desc = QLineEdit()
        form.addRow("Date:", self.dlg_date)
        form.addRow("Description:", self.dlg_desc)
        dlg_layout.addLayout(form)

        lines_box = QGroupBox("Transaction Lines (Double-entry)")
        lines_layout = QVBoxLayout(lines_box)

        legend_html = """
        <span style='color:#2e7d32; font-weight:bold;'>■ Asset</span> &nbsp;&nbsp;
        <span style='color:#c62828; font-weight:bold;'>■ Expense</span> &nbsp;&nbsp;
        <span style='color:#1565c0; font-weight:bold;'>■ Equity</span> &nbsp;&nbsp;
        <span style='color:#6a1b9a; font-weight:bold;'>■ Revenue</span> &nbsp;&nbsp;
        <span style='color:#333333; font-weight:bold;'>■ Liability</span>
        """
        legend_label = QLabel(legend_html)
        legend_label.setTextFormat(Qt.TextFormat.RichText)
        legend_label.setStyleSheet("margin-bottom: 4px;")
        lines_layout.addWidget(legend_label)

        self.lines_table = QTableWidget()
        self.lines_table.setColumnCount(6)
        self.lines_table.setHorizontalHeaderLabels(["Account", "Debit", "Credit", "Currency", "Rate", ""])
        self.lines_table.setRowCount(0)
        self.lines_table.setSortingEnabled(False)

        header = self.lines_table.horizontalHeader()
        header.setSectionResizeMode(self.COL_DEBIT, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_CREDIT, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_CCY, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_RATE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_DELETE, QHeaderView.ResizeMode.Fixed)
        self.lines_table.setColumnWidth(self.COL_DELETE, 120)
        header.setSectionResizeMode(self.COL_ACCOUNT, QHeaderView.ResizeMode.Interactive)

        stretch_account_column(self.lines_table, self.COL_ACCOUNT,
                               [self.COL_DEBIT, self.COL_CREDIT, self.COL_CCY, self.COL_RATE, self.COL_DELETE])

        num_delegate = _NumericDelegate(self.lines_table)
        self.lines_table.setItemDelegateForColumn(self.COL_DEBIT, num_delegate)
        self.lines_table.setItemDelegateForColumn(self.COL_CREDIT, num_delegate)
        self.lines_table.setItemDelegateForColumn(self.COL_RATE, _NumericDelegate(self.lines_table, decimals=12))
        lines_layout.addWidget(self.lines_table)

        totals_layout = QHBoxLayout()
        self.totals_label = QLabel("Total Debit: 0.00    Total Credit: 0.00")
        totals_layout.addWidget(self.totals_label)
        totals_layout.addStretch()
        lines_layout.addLayout(totals_layout)

        add_btn = QPushButton("Add Line")
        add_btn.clicked.connect(lambda: self.create_line_row())
        lines_layout.addWidget(add_btn)
        dlg_layout.addWidget(lines_box)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.validate_and_accept)
        buttons.rejected.connect(self.reject)
        dlg_layout.addWidget(buttons)

        self._fx_setup()
        self.create_line_row()
        self.create_line_row()
        self._update_totals()

    def create_line_row(self, account=None, debit="0.00", credit="0.00"):
        r = self.lines_table.rowCount()
        self.lines_table.insertRow(r)
        acc_combo = create_account_combo(self.ledger, account)
        self.lines_table.setCellWidget(r, self.COL_ACCOUNT, acc_combo)

        dr_item = QTableWidgetItem(str(debit))
        dr_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lines_table.setItem(r, self.COL_DEBIT, dr_item)

        cr_item = QTableWidgetItem(str(credit))
        cr_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lines_table.setItem(r, self.COL_CREDIT, cr_item)

        del_btn = QPushButton("Delete")
        del_btn.clicked.connect(lambda: self._delete_row(del_btn))
        self.lines_table.setCellWidget(r, self.COL_DELETE, del_btn)

        acc_combo.currentIndexChanged.connect(lambda *_: self._on_account_changed(acc_combo))
        self._init_row_fx(r)

    def _delete_row(self, btn):
        for rr in range(self.lines_table.rowCount()):
            if self.lines_table.cellWidget(rr, self.COL_DELETE) is btn:
                self.lines_table.removeRow(rr)
                self._update_totals()
                return

    def validate_and_accept(self):
        lines_data = []
        for i in range(self.lines_table.rowCount()):
            acc_widget = self.lines_table.cellWidget(i, self.COL_ACCOUNT)
            if acc_widget is None:
                QMessageBox.warning(self, "Error", f"Row {i + 1} has no account selector.")
                return
            account = acc_widget.currentData()
            if not account:
                QMessageBox.warning(self, "No accounts available", "Create at least one account before adding transactions.")
                return

            _acc, dr_text, cr_text = self._row_values(i)
            converted = self._row_fx(i, account, dr_text, cr_text)
            if converted is None:                       # base-currency row: exactly as before
                lines_data.append((account, dr_text, cr_text))
                continue
            base_dr, base_cr, fx = converted
            if base_dr is None:                         # fx is an error message here
                QMessageBox.warning(self, "Exchange Rate Needed", fx)
                return
            lines_data.append((account, base_dr, base_cr, fx) if isinstance(fx, FxInfo)
                              else (account, base_dr, base_cr))

        self.transaction_data = (
            self.dlg_date.date().toString("yyyy-MM-dd"),
            self.dlg_desc.text().strip(),
            lines_data
        )
        super().accept()

    def get_data(self):
        return self.transaction_data


class EditTransactionDialog(_FxLinesMixin, QDialog):
    COL_ACCOUNT = 0
    COL_DEBIT = 1
    COL_CREDIT = 2
    COL_CCY = 3
    COL_RATE = 4
    COL_LINEID = 5
    COL_DELETE = 6

    def __init__(self, ledger: GeneralLedger, tx, parent=None):
        super().__init__(parent)
        self.ledger = ledger
        self.tx = tx
        self.transaction_data = None
        self._setup_ui()

    def _setup_ui(self):
        self.setWindowTitle("Edit Transaction")
        self.resize(700, 600)
        self.setMinimumSize(500, 400)

        dlg_layout = QVBoxLayout(self)
        form = QFormLayout()
        self.dlg_date = QDateEdit()
        self.dlg_date.setCalendarPopup(True)
        try:
            dt = datetime.strptime(self.tx.date[:10], "%Y-%m-%d")
            self.dlg_date.setDate(QDate(dt.year, dt.month, dt.day))
        except Exception:
            self.dlg_date.setDate(QDate.currentDate())

        self.dlg_desc = QLineEdit()
        self.dlg_desc.setText(self.tx.description or "")
        form.addRow("Date:", self.dlg_date)
        form.addRow("Description:", self.dlg_desc)
        dlg_layout.addLayout(form)

        lines_box = QGroupBox("Transaction Lines (Double-entry)")
        lines_layout = QVBoxLayout(lines_box)

        legend_html = """
        <span style='color:#2e7d32; font-weight:bold;'>■ Asset</span> &nbsp;&nbsp;
        <span style='color:#c62828; font-weight:bold;'>■ Expense</span> &nbsp;&nbsp;
        <span style='color:#1565c0; font-weight:bold;'>■ Equity</span> &nbsp;&nbsp;
        <span style='color:#6a1b9a; font-weight:bold;'>■ Revenue</span> &nbsp;&nbsp;
        <span style='color:#333333; font-weight:bold;'>■ Liability</span>
        """
        legend_label = QLabel(legend_html)
        legend_label.setTextFormat(Qt.TextFormat.RichText)
        legend_label.setStyleSheet("margin-bottom: 4px;")
        lines_layout.addWidget(legend_label)

        self.lines_table = QTableWidget()
        self.lines_table.setColumnCount(7)
        self.lines_table.setHorizontalHeaderLabels(["Account", "Debit", "Credit", "Currency", "Rate", "LineId", ""])
        self.lines_table.setColumnHidden(self.COL_LINEID, True)
        self.lines_table.setRowCount(0)
        self.lines_table.setSortingEnabled(False)

        header = self.lines_table.horizontalHeader()
        header.setSectionResizeMode(self.COL_DEBIT, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_CREDIT, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_CCY, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_RATE, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(self.COL_DELETE, QHeaderView.ResizeMode.Fixed)
        self.lines_table.setColumnWidth(self.COL_DELETE, 120)
        header.setSectionResizeMode(self.COL_ACCOUNT, QHeaderView.ResizeMode.Interactive)

        stretch_account_column(self.lines_table, self.COL_ACCOUNT,
                               [self.COL_DEBIT, self.COL_CREDIT, self.COL_CCY, self.COL_RATE, self.COL_DELETE])

        num_delegate = _NumericDelegate(self.lines_table)
        self.lines_table.setItemDelegateForColumn(self.COL_DEBIT, num_delegate)
        self.lines_table.setItemDelegateForColumn(self.COL_CREDIT, num_delegate)
        self.lines_table.setItemDelegateForColumn(self.COL_RATE, _NumericDelegate(self.lines_table, decimals=12))
        lines_layout.addWidget(self.lines_table)

        totals_layout = QHBoxLayout()
        self.totals_label = QLabel("Total Debit: 0.00    Total Credit: 0.00")
        totals_layout.addWidget(self.totals_label)
        totals_layout.addStretch()
        lines_layout.addLayout(totals_layout)

        add_btn = QPushButton("Add Line")
        add_btn.clicked.connect(lambda: self.create_line_row())
        lines_layout.addWidget(add_btn)
        dlg_layout.addWidget(lines_box)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.validate_and_accept)
        buttons.rejected.connect(self.reject)
        dlg_layout.addWidget(buttons)

        self._fx_setup()
        for line in self.tx.lines:
            # A foreign line is shown in its own currency, with the rate it was posted at.
            if line.fx is not None:
                self.create_line_row(line.account_name, line.native_dr, line.native_cr, line.id, fx=line.fx)
            else:
                self.create_line_row(line.account_name, line.dr, line.cr, line.id)

        self._update_totals()

    def create_line_row(self, account=None, debit="0.00", credit="0.00", line_id="", fx: Optional[FxInfo] = None):
        r = self.lines_table.rowCount()
        self.lines_table.insertRow(r)
        acc_combo = create_account_combo(self.ledger, account)
        self.lines_table.setCellWidget(r, self.COL_ACCOUNT, acc_combo)

        dr_item = QTableWidgetItem(str(debit))
        dr_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lines_table.setItem(r, self.COL_DEBIT, dr_item)

        cr_item = QTableWidgetItem(str(credit))
        cr_item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.lines_table.setItem(r, self.COL_CREDIT, cr_item)

        line_id_item = QTableWidgetItem(str(line_id) if line_id not in (None, "") else "")
        line_id_item.setFlags(line_id_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.lines_table.setItem(r, self.COL_LINEID, line_id_item)

        del_btn = QPushButton("Delete")
        del_btn.clicked.connect(lambda: self._delete_row(del_btn))
        self.lines_table.setCellWidget(r, self.COL_DELETE, del_btn)

        acc_combo.currentIndexChanged.connect(lambda *_: self._on_account_changed(acc_combo))
        self._init_row_fx(r, fx)

    def _delete_row(self, btn):
        for rr in range(self.lines_table.rowCount()):
            if self.lines_table.cellWidget(rr, self.COL_DELETE) is btn:
                self.lines_table.removeRow(rr)
                self._update_totals()
                return

    def validate_and_accept(self):
        new_lines = []
        for i in range(self.lines_table.rowCount()):
            acc_widget = self.lines_table.cellWidget(i, self.COL_ACCOUNT)
            if acc_widget is None:
                QMessageBox.warning(self, "Error", f"Row {i + 1} has no account selector.")
                return
            account = acc_widget.currentData()
            if not account:
                QMessageBox.warning(self, "No accounts available", "Create at least one account before editing transactions.")
                return

            _acc, dr_text, cr_text = self._row_values(i)
            line_id_item = self.lines_table.item(i, self.COL_LINEID)
            line_id_text = line_id_item.text().strip() if line_id_item is not None else ""
            line_id = int(line_id_text) if line_id_text else None

            converted = self._row_fx(i, account, dr_text, cr_text)
            if converted is None:                       # base-currency row: exactly as before
                new_lines.append((line_id, account, dr_text, cr_text))
                continue
            base_dr, base_cr, fx = converted
            if base_dr is None:                         # fx is an error message here
                QMessageBox.warning(self, "Exchange Rate Needed", fx)
                return
            new_lines.append((line_id, account, base_dr, base_cr, fx) if isinstance(fx, FxInfo)
                             else (line_id, account, base_dr, base_cr))

        self.transaction_data = (
            self.dlg_date.date().toString("yyyy-MM-dd"),
            self.dlg_desc.text().strip(),
            new_lines
        )
        super().accept()

    def get_data(self):
        return self.transaction_data
