# investment_forms.py
# For CogniFinance -- the action forms (Buy, Sell, Income, DRIP, Split, Undo)
# and the lot picker, shared by the Pro and Simple Investments screens.
#
# Why it exists: each screen used to build these forms itself, with its own
# fields, its own validation and its own handler, and they drifted (different
# wording, different lot-picking flow, one of them keeping a stale lot choice
# after the quantity changed). A form now exists once. What a screen decides is
# WHERE it appears (an inline box on Pro, a dialog on Simple) and how a refusal
# is worded for its reader; the fields, the checks and the engine call are
# here.
#
# The contract every form follows:
#   * submit() validates what was typed, makes the engine call and returns a
#     FormResult. It never shows a message box about the outcome; the host
#     decides how to say it. (The lot picker's own pre-checks and the explicit
#     "Select lots..." button are the one interactive exception.)
#   * The outcome says what happened: OK, INVALID (something typed isn't a
#     usable number), REFUSED (the engine, or a missing choice, said no) or
#     CANCELLED (the person backed out of the lot picker; say nothing).
#   * reset() clears what was typed after a success but keeps the chosen
#     holding, date and cash account, so several entries in a row are quick.
#   * No colours or fonts are set here. Secondary text is a QLabel with the
#     object name "Muted"; the host's stylesheet decides how that looks.
#     `themed=True` uses ThemedComboBox (Simple); Pro passes False and keeps
#     plain combo boxes.
#
# Nothing here decides what is stored; every write goes through the engine.

import logging
from decimal import Decimal, InvalidOperation
from typing import List, NamedTuple, Optional, Sequence, Tuple

from PyQt6.QtCore import QDate
from PyQt6.QtWidgets import (
    QWidget, QFormLayout, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QComboBox, QDateEdit,
    QPushButton, QCheckBox, QDialog, QDialogButtonBox, QMessageBox, QTableWidget, QTableWidgetItem,
    QHeaderView, QAbstractItemView,
)

from crypto_engine import VALID_COST_BASIS_METHODS as CRYPTO_COST_METHODS, VALID_REWARD_KINDS
from investment_engine import DISTRIBUTION_TYPES, DISTRIBUTION_LABELS, RETURN_OF_CAPITAL
from investment_engine import VALID_COST_BASIS_METHODS as INV_COST_METHODS, VALID_TAX_STATUSES
from investment_support import (
    decimal_from_field, fmt_qty, report_lines_for, save_brokerage_account, from_engine,
    FormResult, OK, INVALID, REFUSED, CANCELLED, CONFIRM, NO_CHANGE,
)
from lot_matcher import Lot, LotMatcherError, SELECTION_ORDERS, select_lots
import price_history
from themed_combo import ThemedComboBox

logger = logging.getLogger(__name__)

ZERO = Decimal("0.00")

# ---------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------
# The outcome constants and FormResult live in investment_support.py (no Qt),
# so screens that call the logic directly can use them too; they are
# re-exported here because forms are where most callers meet them.

NO_HOLDING = "Choose a holding first."

_from_engine = from_engine


# ---------------------------------------------------------------------
# Lot picker
# ---------------------------------------------------------------------

class LotPickerDialog(QDialog):
    """Choose which open lots a specific-lot (SPECIFIC method) sale uses.

    One row per open lot with an editable "Sell Qty". The OK button stays
    disabled until the selection is valid: every entry a non-negative
    number no larger than the lot, and the total exactly the sale
    quantity. Quick-fill buttons give a starting point (oldest / newest /
    highest cost first) to adjust by hand -- offering them is not a claim
    that any of those orders is acceptable for a given tax authority.
    Lots are read fresh by the caller each time the dialog is opened, so
    the ids it returns match what the engine will see."""

    _FILL_BUTTONS = (("fifo", "Oldest first"), ("lifo", "Newest first"), ("hifo", "Highest cost first"))

    def __init__(self, parent, holding_label: str, lots: List[Lot], quantity: Decimal):
        super().__init__(parent)
        self.setWindowTitle(f"Select lots to sell \u2014 {holding_label}")
        self.setMinimumWidth(520)
        self._quantity = quantity
        self._lots = sorted(lots, key=lambda l: (l.date_acquired, int(l.id) if str(l.id).isdigit() else -1))

        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"Selling {fmt_qty(quantity)} units of {holding_label}. "
                                f"Enter how many to take from each lot."))

        self.table = QTableWidget(len(self._lots), 4)
        self.table.setHorizontalHeaderLabels(["Acquired", "Open Qty", "Cost/Unit", "Sell Qty"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self._edits: List[QLineEdit] = []
        for r, lot in enumerate(self._lots):
            for c, text in enumerate((lot.date_acquired, str(lot.quantity), f"{lot.cost_basis_per_unit:.4f}")):
                self.table.setItem(r, c, QTableWidgetItem(text))
            edit = QLineEdit()
            edit.setPlaceholderText("0")
            edit.textChanged.connect(self._update_state)
            self.table.setCellWidget(r, 3, edit)
            self._edits.append(edit)
        layout.addWidget(self.table)

        fill_row = QHBoxLayout()
        fill_row.addWidget(QLabel("Quick fill:"))
        for order, caption in self._FILL_BUTTONS:
            btn = QPushButton(caption)
            btn.clicked.connect(lambda _checked=False, o=order: self.fill(o))
            fill_row.addWidget(btn)
        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self.clear)
        fill_row.addWidget(clear_btn)
        fill_row.addStretch()
        layout.addLayout(fill_row)

        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self._update_state()

    def fill(self, order: str):
        """Replace the entries with a suggested selection (see select_lots)."""
        if order not in SELECTION_ORDERS:
            return
        try:
            picked = dict(select_lots(self._lots, self._quantity, order))
        except LotMatcherError as e:
            self.status.setText(str(e))
            return
        for lot, edit in zip(self._lots, self._edits):
            edit.setText(str(picked[lot.id]) if lot.id in picked else "")

    def clear(self):
        for edit in self._edits:
            edit.clear()

    def _parse(self):
        """(selections, total, error). `error` is None when every entry is usable."""
        selections: List[tuple] = []
        total = ZERO
        error = None
        for n, (lot, edit) in enumerate(zip(self._lots, self._edits), start=1):
            text = edit.text().strip().replace(",", "")
            if not text:
                continue
            try:
                qty = Decimal(text)
            except InvalidOperation:
                error = error or f"Row {n}: '{edit.text().strip()}' isn't a number."
                continue
            if qty < ZERO:
                error = error or f"Row {n}: quantity can't be negative."
                continue
            if qty > lot.quantity:
                error = error or f"Row {n}: only {fmt_qty(lot.quantity)} units are open in that lot."
                continue
            total += qty
            if qty > ZERO:
                selections.append((lot.id, qty))
        return selections, total, error

    def _update_state(self, *_args):
        selections, total, error = self._parse()
        cost = ZERO
        by_id = {lot.id: lot for lot in self._lots}
        for lot_id, qty in selections:
            cost += qty * by_id[lot_id].cost_basis_per_unit
        if error:
            text, ok = error, False
        elif total == self._quantity:
            text, ok = f"Selected {fmt_qty(total)} of {fmt_qty(self._quantity)} units \u2014 cost basis {cost:.2f}.", True
        elif total < self._quantity:
            text, ok = (f"Selected {fmt_qty(total)} of {fmt_qty(self._quantity)} units \u2014 "
                        f"{fmt_qty(self._quantity - total)} more needed."), False
        else:
            text, ok = (f"Selected {fmt_qty(total)} of {fmt_qty(self._quantity)} units \u2014 "
                        f"{fmt_qty(total - self._quantity)} too many."), False
        self.status.setText(text)
        self.status.setStyleSheet("color: #2e7d32;" if ok else "color: #b00020;")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(ok)

    def get_selections(self) -> List[tuple]:
        """[(lot_id, Decimal quantity), ...] for the lots with a non-zero entry."""
        return self._parse()[0]


# ---------------------------------------------------------------------
# Form base
# ---------------------------------------------------------------------

class ActionForm(QWidget):
    """Base for the action forms. Subclasses add their fields in __init__ and
    implement _perform(); everything a host needs is here."""

    title = ""      # a dialog title, e.g. "Record Buy"
    caption = ""    # the caption of an inline submit button

    def __init__(self, engine, positions: Sequence[tuple] = (), show_account: bool = False,
                 cash_names: Sequence[str] = (), themed: bool = False, parent=None):
        super().__init__(parent)
        self.engine = engine
        self._themed = themed
        self._combos: List[QComboBox] = []
        self._position_combos: List[QComboBox] = []
        self._cash_combos: List[QComboBox] = []
        self._account_combos: List[QComboBox] = []
        self._entries: List[Tuple[QLineEdit, str]] = []
        self._form = QFormLayout(self)
        self._form.setContentsMargins(0, 0, 0, 0)
        self._form.setSpacing(8)
        self._positions = list(positions)
        self._show_account = show_account
        self._cash_names = list(cash_names)

    # ----- building blocks -----

    def _combo(self) -> QComboBox:
        combo = ThemedComboBox() if self._themed else QComboBox()
        self._combos.append(combo)
        return combo

    def _position_combo(self, label: str) -> QComboBox:
        combo = self._combo()
        self._position_combos.append(combo)
        self._form.addRow(label, combo)
        self._fill_positions(combo)
        return combo

    def _account_combo(self, label: str = "Brokerage account:") -> QComboBox:
        combo = self._combo()
        self._account_combos.append(combo)
        self._form.addRow(label, combo)
        return combo

    def _cash_combo(self, label: str = "Cash account:") -> QComboBox:
        combo = self._combo()
        self._cash_combos.append(combo)
        self._form.addRow(label, combo)
        combo.addItems(self._cash_names)
        return combo

    def _date_edit(self, label: str = "Date:") -> QDateEdit:
        edit = QDateEdit(QDate.currentDate())
        edit.setCalendarPopup(True)
        self._form.addRow(label, edit)
        return edit

    def _entry(self, label: str, default: str = "", placeholder: str = "") -> QLineEdit:
        edit = QLineEdit(default)
        if placeholder:
            edit.setPlaceholderText(placeholder)
        self._entries.append((edit, default))
        self._form.addRow(label, edit)
        return edit

    def _note(self, text: str) -> QLabel:
        note = QLabel(text)
        note.setWordWrap(True)
        note.setObjectName("Muted")
        self._form.addRow(note)
        return note

    # ----- choices the host refreshes -----

    def _fill_positions(self, combo: QComboBox):
        """Fill a position picker from (symbol, account) tuples, keeping the
        current choice. The visible text may carry the account; the engine is
        only ever given the item data."""
        current = combo.currentData()
        combo.clear()
        for symbol, account in self._positions:
            combo.addItem(f"{symbol} \u2014 {account}" if self._show_account else symbol, (symbol, account))
        if current is not None:
            for i in range(combo.count()):
                if combo.itemData(i) == current:
                    combo.setCurrentIndex(i)
                    break

    def set_positions(self, positions: Sequence[tuple], show_account: bool):
        self._positions = list(positions)
        self._show_account = show_account
        for combo in self._position_combos:
            self._fill_positions(combo)

    def set_cash_names(self, names: Sequence[str]):
        self._cash_names = list(names)
        for combo in self._cash_combos:
            current = combo.currentText()
            combo.clear()
            combo.addItems(self._cash_names)
            idx = combo.findText(current)
            if idx >= 0:
                combo.setCurrentIndex(idx)

    def set_account_names(self, names: Sequence[str]):
        """Refill the brokerage-account pickers, keeping the current choice."""
        for combo in self._account_combos:
            current = combo.currentText()
            combo.clear()
            combo.addItems(list(names))
            idx = combo.findText(current)
            if idx >= 0:
                combo.setCurrentIndex(idx)

    def set_choices(self, positions: Sequence[tuple], show_account: bool, cash_names: Sequence[str],
                    account_names: Optional[Sequence[str]] = None):
        self.set_positions(positions, show_account)
        self.set_cash_names(cash_names)
        if account_names is not None:
            self.set_account_names(account_names)

    # ----- the contract -----

    @staticmethod
    def _position_of(combo: QComboBox):
        """(symbol, account) behind a position combo's current item, or ("", None)."""
        data = combo.currentData()
        if not data:
            return "", None
        return data[0], data[1]

    @staticmethod
    def _date_text(edit: QDateEdit) -> str:
        return edit.date().toString("yyyy-MM-dd")

    @staticmethod
    def _optional_decimal(edit: QLineEdit, name: str) -> Decimal:
        """A blank optional amount is zero; anything typed must be a valid number."""
        if not edit.text().strip():
            return ZERO
        return decimal_from_field(edit.text(), name)

    def submit(self, confirmed: bool = False) -> FormResult:
        """Validate, make the engine call, report. Never raises for bad input.
        `confirmed` only matters to forms whose action asks first (they answer
        CONFIRM until it is True); the others ignore it."""
        return self._guard(self._perform)

    @staticmethod
    def _guard(perform) -> FormResult:
        try:
            return perform()
        except ValueError as e:
            return FormResult(INVALID, str(e))

    def _perform(self) -> FormResult:
        raise NotImplementedError

    def reset(self):
        """Clear what was typed, back to each field's default. The chosen
        holding, date and cash account stay."""
        for edit, default in self._entries:
            edit.setText(default)

    def preselect(self, symbol: Optional[str], account: Optional[str] = None) -> bool:
        """Choose (symbol, account) in the first holding picker, if it is offered.
        With no account, the first entry for that symbol. Returns whether it was."""
        if not self._position_combos or not symbol:
            return False
        combo = self._position_combos[0]
        for i in range(combo.count()):
            data = combo.itemData(i)
            if data and data[0] == symbol and (account is None or data[1] == account):
                combo.setCurrentIndex(i)
                return True
        return False

    def focus_first(self):
        if self._position_combos:
            self._position_combos[0].setFocus()

    def apply_theme(self, is_dark: bool):
        for combo in self._combos:
            if hasattr(combo, "set_dark_theme"):
                combo.set_dark_theme(is_dark)


# ---------------------------------------------------------------------
# The six forms (investments)
# ---------------------------------------------------------------------

class BuyForm(ActionForm):
    title = "Record Buy"
    caption = "Record Buy"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self.symbol = self._position_combo("Symbol:")
        self.date = self._date_edit()
        self.qty = self._entry("Quantity:")
        self.price = self._entry("Price/unit:")
        self.fees = self._entry("Fees:", "0")
        self.cash = self._cash_combo()

    def _perform(self) -> FormResult:
        symbol, account = self._position_of(self.symbol)
        if not symbol:
            return FormResult(REFUSED, NO_HOLDING)
        qty = decimal_from_field(self.qty.text(), "Quantity")
        price = decimal_from_field(self.price.text(), "Price")
        fees = decimal_from_field(self.fees.text() or "0", "Fees")
        return _from_engine(self.engine.buy(symbol, self._date_text(self.date), qty, price,
                                            self.cash.currentText(), fees=fees, investment_account=account))


class _LotSellForm(ActionForm):
    """What a sell form does once it has a holding picker, a date, a quantity, a
    price, fees and a cash account: a SPECIFIC-method holding needs the lots
    named, so recording the sale opens the lot picker unless the person already
    chose lots for exactly this holding and quantity. The choice is dropped when
    either changes. Investments and crypto share this; a subclass builds its
    fields, sets `_holding_combo`, calls `_build_lot_controls()` and says how a
    holding is labelled and how the engine is called."""

    def _build_lot_controls(self):
        self._selection = None          # (symbol, account, quantity, [(lot_id, qty)]) from the picker
        self.lots_button = QPushButton("Select lots...")
        self._form.addRow("", self.lots_button)
        self.lots_label = self._note("")
        self.lots_button.clicked.connect(self._on_select_lots)
        self._holding_combo.currentIndexChanged.connect(self._on_inputs_changed)
        self.qty.textChanged.connect(self._on_inputs_changed)
        self._update_lot_controls()

    # ----- what a subclass says -----

    def _holding_label(self, symbol: str, account: Optional[str], holding) -> str:
        return f"{symbol} [{account}]" if account else symbol

    def _do_sell(self, symbol: str, account: Optional[str], qty: Decimal, price: Decimal, fees: Decimal,
                 selections) -> FormResult:
        raise NotImplementedError

    # ----- lot picking -----

    def _method(self) -> Optional[str]:
        symbol, account = self._position_of(self._holding_combo)
        if not symbol:
            return None
        holding = self.engine.get_holding(symbol, account)
        return holding.cost_basis_method if holding else None

    def _on_inputs_changed(self, *_args):
        self._selection = None
        self._update_lot_controls()

    def _method_notes(self):
        return {"ACB": "ACB: sold at the pooled average cost.", "FIFO": "FIFO: the oldest lots are sold first."}

    def _update_lot_controls(self):
        """The picker only applies to SPECIFIC holdings; for the others, say how
        the sale will be matched instead."""
        method = self._method()
        self.lots_button.setVisible(method == "SPECIFIC")
        if method == "SPECIFIC":
            sel = self._selection
            symbol, account = self._position_of(self._holding_combo)
            if sel is not None and sel[0] == symbol and sel[1] == account:
                units = sum((q for _id, q in sel[3]), ZERO)
                text = f"{len(sel[3])} lot(s) chosen, {fmt_qty(units)} units."
            else:
                text = "Lots are chosen when you record the sale (or click Select lots)."
        else:
            text = self._method_notes().get(method, "")
        self.lots_label.setText(text)

    def _selection_for(self, symbol: str, account: Optional[str], qty: Decimal):
        sel = self._selection
        if sel is not None and sel[0] == symbol and sel[1] == account and sel[2] == qty:
            return sel[3]
        return None

    def _pick_lots(self, symbol: str, account: Optional[str], qty: Decimal):
        """Open the picker on freshly read lots. Returns (selections, problem):
        selections is None when the person cancelled or there was a problem;
        problem is a (title, text) pair when there was nothing to pick from."""
        lots = self.engine.get_open_lots(symbol, account)
        if not lots:
            return None, ("No lots", f"'{symbol}' has no open lots to sell.")
        available = sum((l.quantity for l in lots), ZERO)
        if qty > available:
            return None, ("Not enough units", f"Only {fmt_qty(available)} units are held; can't sell {fmt_qty(qty)}.")
        holding = self.engine.get_holding(symbol, account)
        dialog = LotPickerDialog(self, self._holding_label(symbol, account, holding), lots, qty)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None, None
        selections = dialog.get_selections()
        self._selection = (symbol, account, qty, selections)
        self._update_lot_controls()
        return selections, None

    def _on_select_lots(self):
        symbol, account = self._position_of(self._holding_combo)
        if not symbol:
            QMessageBox.information(self, "No holding", NO_HOLDING)
            return
        try:
            qty = decimal_from_field(self.qty.text(), "Quantity")
        except ValueError as e:
            QMessageBox.warning(self, "Invalid input", str(e))
            return
        _selections, problem = self._pick_lots(symbol, account, qty)
        if problem:
            QMessageBox.warning(self, problem[0], problem[1])

    # ----- the contract -----

    def set_positions(self, positions, show_account):
        super().set_positions(positions, show_account)
        self._selection = None
        self._update_lot_controls()

    def reset(self):
        super().reset()
        self._selection = None
        self._update_lot_controls()

    def _perform(self) -> FormResult:
        symbol, account = self._position_of(self._holding_combo)
        if not symbol:
            return FormResult(REFUSED, NO_HOLDING)
        qty = decimal_from_field(self.qty.text(), "Quantity")
        price = decimal_from_field(self.price.text(), "Price")
        fees = decimal_from_field(self.fees.text() or "0", "Fees")
        selections = None
        holding = self.engine.get_holding(symbol, account)
        if holding is not None and holding.cost_basis_method == "SPECIFIC":
            selections = self._selection_for(symbol, account, qty)
            if selections is None:
                selections, problem = self._pick_lots(symbol, account, qty)
                if problem:
                    return FormResult(REFUSED, problem[1])
                if selections is None:
                    return FormResult(CANCELLED)        # backed out: nothing is recorded
        return self._do_sell(symbol, account, qty, price, fees, selections)


class SellForm(_LotSellForm):
    title = "Record Sell"
    caption = "Record Sell"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self.symbol = self._holding_combo = self._position_combo("Symbol:")
        self.date = self._date_edit()
        self.qty = self._entry("Quantity:")
        self.price = self._entry("Price/unit:")
        self.fees = self._entry("Fees:", "0")
        self.cash = self._cash_combo()
        self._build_lot_controls()

    def _holding_label(self, symbol, account, holding) -> str:
        return f"{symbol} [{holding.investment_account}]" if holding else symbol

    def _do_sell(self, symbol, account, qty, price, fees, selections) -> FormResult:
        return _from_engine(self.engine.sell(symbol, self._date_text(self.date), qty, price,
                                             self.cash.currentText(), fees=fees,
                                             specific_selections=selections, investment_account=account))


class IncomeForm(ActionForm):
    title = "Record Income / Distribution"
    caption = "Record"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self._note("Amount is the gross figure; withholding tax is the part taken at source "
                   "(cash received = amount - withholding). A return of capital isn't income: "
                   "it lowers cost basis, and anything over the remaining basis is a capital gain.")
        self.symbol = self._position_combo("Symbol:")
        self.dist_type = self._combo()
        self._form.addRow("Type:", self.dist_type)
        for key, (label, _account, _line) in DISTRIBUTION_TYPES.items():
            self.dist_type.addItem(label, key)
        self.dist_type.addItem(DISTRIBUTION_LABELS[RETURN_OF_CAPITAL], RETURN_OF_CAPITAL)
        self.date = self._date_edit()
        self.amount = self._entry("Amount:")
        self.withholding = self._entry("Withholding tax:", placeholder="0")
        self.cash = self._cash_combo()
        self.dist_type.currentIndexChanged.connect(self._on_type_changed)
        self._on_type_changed()

    def _on_type_changed(self, *_args):
        is_roc = self.dist_type.currentData() == RETURN_OF_CAPITAL
        self.withholding.setEnabled(not is_roc)
        if is_roc:
            self.withholding.clear()

    def _perform(self) -> FormResult:
        symbol, account = self._position_of(self.symbol)
        if not symbol:
            return FormResult(REFUSED, NO_HOLDING)
        amount = decimal_from_field(self.amount.text(), "Amount")
        date = self._date_text(self.date)
        cash = self.cash.currentText()
        dist_type = self.dist_type.currentData()
        if dist_type == RETURN_OF_CAPITAL:
            return _from_engine(self.engine.record_return_of_capital(symbol, date, amount, cash,
                                                                     investment_account=account))
        withholding = self._optional_decimal(self.withholding, "Withholding tax")
        return _from_engine(self.engine.record_distribution(symbol, date, amount, cash, dist_type=dist_type,
                                                            withholding_tax=withholding,
                                                            investment_account=account))


class DripForm(ActionForm):
    title = "Record Reinvested Dividend (DRIP)"
    caption = "Record Reinvested Dividend"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self._note("For a distribution that bought more shares instead of paying cash. Records it as income "
                   "and adds the new shares as a lot whose cost basis is the amount reinvested (the gross "
                   "amount less any withholding tax).")
        self.symbol = self._position_combo("Symbol:")
        self.dist_type = self._combo()
        self._form.addRow("Type:", self.dist_type)
        for key, (label, _account, _line) in DISTRIBUTION_TYPES.items():
            self.dist_type.addItem(label, key)
        self.date = self._date_edit()
        self.amount = self._entry("Gross amount:")
        self.withholding = self._entry("Withholding tax:", placeholder="0")
        self.quantity = self._entry("Shares received:")

    def _perform(self) -> FormResult:
        symbol, account = self._position_of(self.symbol)
        if not symbol:
            return FormResult(REFUSED, NO_HOLDING)
        amount = decimal_from_field(self.amount.text(), "Gross amount")
        withholding = self._optional_decimal(self.withholding, "Withholding tax")
        quantity = decimal_from_field(self.quantity.text(), "Shares received")
        return _from_engine(self.engine.record_dividend_reinvestment(
            symbol, self._date_text(self.date), amount, quantity, investment_account=account,
            dist_type=self.dist_type.currentData(), withholding_tax=withholding))


class SplitForm(ActionForm):
    title = "Record Stock Split"
    caption = "Record Split"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self._note("Enter the ratio as new shares for old shares: 2-for-1 is 2 and 1; a 1-for-10 reverse "
                   "split is 1 and 10. Total cost basis is unchanged. Record the split BEFORE any sales on "
                   "or after its effective date.")
        self.symbol = self._position_combo("Symbol:")
        self.date = self._date_edit("Effective date:")
        self.new_shares = self._entry("New shares:")
        self.old_shares = self._entry("For old shares:")

    def _perform(self) -> FormResult:
        symbol, account = self._position_of(self.symbol)
        if not symbol:
            return FormResult(REFUSED, NO_HOLDING)
        new_shares = decimal_from_field(self.new_shares.text(), "New shares")
        old_shares = decimal_from_field(self.old_shares.text(), "Old shares")
        return _from_engine(self.engine.record_stock_split(symbol, self._date_text(self.date), new_shares,
                                                           old_shares, investment_account=account))


class UndoForm(ActionForm):
    title = "Undo Last Transaction"
    caption = "Void Most Recent Transaction"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self._note("Reverses the most recent buy, sell, income, reinvestment or split for the selected "
                   "holding. Transactions must be undone in order, newest first.")
        self.symbol = self._position_combo("Holding:")

    def _perform(self) -> FormResult:
        symbol, account = self._position_of(self.symbol)
        if not symbol:
            return FormResult(REFUSED, NO_HOLDING)
        return _from_engine(self.engine.void_last_transaction(symbol, investment_account=account))


# ---------------------------------------------------------------------
# Setup forms: add a holding, holding settings, accounts, affiliated
# purchases, CSV import settings
# ---------------------------------------------------------------------

class AddHoldingForm(ActionForm):
    title = "Add Holding"
    caption = "Add Holding"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self.symbol = self._entry("Symbol:")
        self.account = self._account_combo()
        self.ledger_name = self._entry("Ledger account name:", placeholder="Blank = auto (Investment: SYMBOL)")
        self.report_line = self._combo()
        self._form.addRow("Report line:", self.report_line)
        self.report_line.addItems(report_lines_for("Investments"))
        self.method = self._combo()
        self._form.addRow("Cost-basis method:", self.method)
        self.method.addItems(INV_COST_METHODS)
        self.price_currency = self._entry("Price currency:", placeholder="Blank = base currency")
        self.price_currency.setToolTip("The currency this holding's market price is quoted in "
                                       "(e.g. USD for a US listing). Only affects market value.")
        self.set_account_names([a.name for a in engine.list_investment_accounts()] if engine is not None else [])

    def _perform(self) -> FormResult:
        symbol = self.symbol.text().strip()
        if not symbol:
            raise ValueError("Symbol is required.")
        brokerage = self.account.currentText()
        account_name = self.ledger_name.text().strip() or self.engine.default_ledger_account_name(symbol, brokerage)
        return _from_engine(self.engine.add_holding(
            symbol, account_name, self.report_line.currentText(), cost_basis_method=self.method.currentText(),
            investment_account=brokerage, price_currency=self.price_currency.text().strip() or None))


class HoldingSettingsForm(ActionForm):
    """Settings of one existing holding: how sales are matched to cost, and the
    currency its market price is quoted in. One holding picker, two actions:
    submit_method() and submit_currency() (submit() is the first)."""
    title = "Holding Settings"
    caption = "Change Method..."
    currency_caption = "Set Price Currency"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self._note("How future sales of a holding are matched to cost. ACB (average cost) keeps one pooled "
                   "lot per holding; switching to it merges the open lots into one, which Undo can't reverse "
                   "(it is logged). Sales already recorded never change.")
        self.symbol = self._position_combo("Holding:")
        self.method = self._combo()
        self._form.addRow("Method:", self.method)
        self.method.addItems(INV_COST_METHODS)
        self.price_currency = self._entry("Price currency:", placeholder="Blank = base currency")
        self._note("The currency this holding's market price is quoted in. It only affects the "
                   "market value shown, not cost basis or the ledger.")
        self.symbol.currentIndexChanged.connect(self._sync)
        self._sync()

    def _sync(self, *_args):
        """Show the selected holding's current method and price currency."""
        if self.engine is None:
            return
        symbol, account = self._position_of(self.symbol)
        if not symbol:
            return
        holding = self.engine.get_holding(symbol, account)
        if holding is not None:
            idx = self.method.findText(holding.cost_basis_method)
            if idx >= 0:
                self.method.setCurrentIndex(idx)
            self.price_currency.setText(holding.price_currency or "")

    def reset(self):
        pass        # these show the holding's stored settings, not typed-in values

    def submit(self, confirmed: bool = False) -> FormResult:
        return self.submit_method(confirmed)

    def submit_method(self, confirmed: bool = False) -> FormResult:
        return self._guard(lambda: self._change_method(confirmed))

    def submit_currency(self, confirmed: bool = False) -> FormResult:
        return self._guard(self._set_currency)

    def _change_method(self, confirmed: bool) -> FormResult:
        symbol, account = self._position_of(self.symbol)
        if not symbol:
            return FormResult(REFUSED, NO_HOLDING)
        new_method = self.method.currentText()
        holding = self.engine.get_holding(symbol, account)
        if holding is None:
            return FormResult(REFUSED, f"'{symbol}' was not found.")
        if holding.cost_basis_method == new_method:
            return FormResult(NO_CHANGE, f"'{symbol}' already uses {new_method}.")
        if not confirmed:
            detail = ""
            if new_method == "ACB":
                lot_count = len(self.engine.get_open_lots(symbol, account))
                if lot_count > 1:
                    detail = (f"\n\nIts {lot_count} open lots will be merged into one lot at their average cost. "
                              "Total cost basis is preserved, but individual lot dates and costs are discarded, "
                              "and Undo can't reverse this.")
            return FormResult(
                CONFIRM,
                f"Change {symbol} from {holding.cost_basis_method} to {new_method}?{detail}\n\n"
                "Sales already recorded are not affected.",
                title="Change cost basis method?")
        return _from_engine(self.engine.set_cost_basis_method(symbol, new_method, investment_account=account))

    def _set_currency(self) -> FormResult:
        symbol, account = self._position_of(self.symbol)
        if not symbol:
            return FormResult(REFUSED, NO_HOLDING)
        return _from_engine(self.engine.set_price_currency(
            symbol, self.price_currency.text().strip() or None, investment_account=account))


class BrokerageAccountForm(ActionForm):
    """Add a brokerage account, or change an existing one's tax status."""
    title = "Brokerage Account"
    caption = "Add / Update Account"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self._note("Where a holding lives. The same symbol can be held in several accounts, each with its own "
                   "lots and gains. Sheltered accounts (TFSA, RRSP, IRA...) are tracked in full but can be left "
                   "out of tax reports. Entering an existing name updates its tax status.")
        self.name = self._entry("Account name:")
        self.status = self._combo()
        self._form.addRow("Tax status:", self.status)
        self.status.addItems(VALID_TAX_STATUSES)

    def submit(self, confirmed: bool = False) -> FormResult:
        return save_brokerage_account(self.engine, self.name.text(), self.status.currentText(), confirmed)


class AffiliatedPurchaseForm(ActionForm):
    """A purchase by a spouse or a corporation you control, recorded so a loss
    that the superficial-loss rule would deny isn't claimed. No ledger entry."""
    title = "Record Affiliated Purchase"
    caption = "Record Purchase"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self._note("The rule counts these as yours. Record them so a loss isn't claimed that the CRA would deny. "
                   "No ledger entry is made; any loss they cause is permanently denied to you.")
        self.symbol = self._entry("Symbol:", placeholder="Symbol")
        self.date = self._date_edit()
        self.quantity = self._entry("Units:", placeholder="Units")
        self.note = self._entry("Note:", placeholder="Whose account (optional)")

    def _perform(self) -> FormResult:
        quantity = decimal_from_field(self.quantity.text(), "Units")
        return _from_engine(self.engine.record_affiliated_acquisition(
            self.symbol.text(), self._date_text(self.date), quantity, self.note.text()))


class ImportSettings(NamedTuple):
    brokerage: str
    cash_account: str
    report_line: str
    method: str
    dividend_type: str


class ImportSettingsForm(ActionForm):
    """The choices that go with an investment CSV import. It makes no engine
    call: submit() checks that an import can go ahead and settings() returns
    what to import with."""
    title = "Import Investment Transactions CSV"
    caption = "Import CSV..."

    _DIVIDEND_TYPES = ("dividend", "dividend_eligible", "dividend_non_eligible", "foreign_income")

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self._note("Works with any brokerage export -- you'll map its columns after picking the file. Every row "
                   "goes into the brokerage account chosen below (import each account's export separately). "
                   "Unseen symbols are auto-added as new holdings using the settings below.")
        self.account = self._account_combo()
        self.cash = self._cash_combo()
        self.report_line = self._combo()
        self._form.addRow("New-holding report line:", self.report_line)
        self.report_line.addItems(report_lines_for("Investments"))
        self.method = self._combo()
        self._form.addRow("New-holding cost method:", self.method)
        self.method.addItems(INV_COST_METHODS)
        self.dividend_type = self._combo()
        self._form.addRow("Dividend rows are:", self.dividend_type)
        for key in self._DIVIDEND_TYPES:
            self.dividend_type.addItem(DISTRIBUTION_TYPES[key][0], key)
        self.set_account_names([a.name for a in engine.list_investment_accounts()] if engine is not None else [])

    def _perform(self) -> FormResult:
        if not self.cash.currentText():
            return FormResult(REFUSED, "Add a cash/asset account first.", title="No cash account")
        if not self.account.currentText():
            return FormResult(REFUSED, "Add a brokerage account first.", title="No brokerage account")
        return FormResult(OK)

    def reset(self):
        pass

    def settings(self) -> ImportSettings:
        return ImportSettings(self.account.currentText(), self.cash.currentText(), self.report_line.currentText(),
                              self.method.currentText(), self.dividend_type.currentData())


# ---------------------------------------------------------------------
# Crypto forms
# ---------------------------------------------------------------------
# Crypto positions are (asset, wallet) pairs where an investment position is
# (symbol, brokerage account), so the position pickers, `preselect` and the lot
# picker work the same way. A "wallet" combo is filled from the engine's wallets
# and refreshed through set_account_names(), like the brokerage-account pickers.

NO_WALLET = "Add a wallet or exchange account first."


def _wallet_names(engine) -> List[str]:
    return [w.name for w in engine.list_wallets()] if engine is not None else []


class CryptoBuyForm(ActionForm):
    title = "Record Crypto Buy"
    caption = "Record Buy"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self.asset = self._position_combo("Asset:")
        self.date = self._date_edit()
        self.qty = self._entry("Quantity:")
        self.price = self._entry("Price/unit:")
        self.fees = self._entry("Fees:", "0")
        self.cash = self._cash_combo()

    def _perform(self) -> FormResult:
        asset, wallet = self._position_of(self.asset)
        if not asset:
            return FormResult(REFUSED, NO_HOLDING)
        qty = decimal_from_field(self.qty.text(), "Quantity")
        price = decimal_from_field(self.price.text(), "Price")
        fees = decimal_from_field(self.fees.text() or "0", "Fees")
        return _from_engine(self.engine.buy(asset, wallet, self._date_text(self.date), qty, price,
                                            self.cash.currentText(), fees=fees))


class CryptoSellForm(_LotSellForm):
    title = "Record Crypto Sell"
    caption = "Record Sell"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self.asset = self._holding_combo = self._position_combo("Asset:")
        self.date = self._date_edit()
        self.qty = self._entry("Quantity:")
        self.price = self._entry("Price/unit:")
        self.fees = self._entry("Fees:", "0")
        self.cash = self._cash_combo()
        self._build_lot_controls()

    def _do_sell(self, symbol, account, qty, price, fees, selections) -> FormResult:
        return _from_engine(self.engine.sell(symbol, account, self._date_text(self.date), qty, price,
                                             self.cash.currentText(), fees=fees, specific_selections=selections))


class CryptoTransferForm(ActionForm):
    """Move units between two wallets you own. Not a sale: the lots move with
    their original cost and date. A network fee paid in the asset itself is a
    small disposal (the engine books it as one); a fee paid in cash is not
    handled here."""
    title = "Transfer Between Wallets"
    caption = "Record Transfer"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self._note("Moves units between wallets or exchange accounts you own. It isn't a sale: the units keep "
                   "their original cost and acquisition date, and the CRA says a transfer between your own "
                   "wallets is generally not a taxable disposition. Both wallets need a holding of the asset.")
        self.asset = self._combo()
        self._form.addRow("Asset:", self.asset)
        self.from_wallet = self._account_combo("From wallet:")
        self.to_wallet = self._account_combo("To wallet:")
        self.date = self._date_edit()
        self.qty = self._entry("Quantity:")
        self.fee = self._entry("Network fee (units):", "0")
        self.fee_in_kind = QCheckBox("Fee paid in-kind (from the transferred asset)")
        self.fee_in_kind.setChecked(True)
        self._form.addRow(self.fee_in_kind)
        self._note("A fee paid in the asset itself is booked as a disposal of those units with no proceeds, so its "
                   "whole cost shows up as a small realized loss. The CRA's published guidance doesn't address "
                   "this case by name; ask a tax professional if the amounts are significant.")
        self._fill_assets()
        self.set_account_names(_wallet_names(engine))

    def _fill_assets(self):
        current = self.asset.currentText()
        self.asset.clear()
        self.asset.addItems(sorted({asset for asset, _wallet in self._positions}))
        idx = self.asset.findText(current)
        if idx >= 0:
            self.asset.setCurrentIndex(idx)

    def set_positions(self, positions, show_account):
        super().set_positions(positions, show_account)
        self._fill_assets()

    def set_account_names(self, names):
        super().set_account_names(names)
        self._separate_wallets()

    def _separate_wallets(self):
        """Start with two different wallets when there are two to choose from,
        rather than a form that is refused as it opens."""
        if self.to_wallet.count() > 1 and self.from_wallet.currentIndex() == self.to_wallet.currentIndex():
            self.to_wallet.setCurrentIndex(1 if self.from_wallet.currentIndex() == 0 else 0)

    def preselect(self, symbol, account=None) -> bool:
        idx = self.asset.findText(symbol or "")
        if idx < 0:
            return False
        self.asset.setCurrentIndex(idx)
        if account:
            wallet_idx = self.from_wallet.findText(account)
            if wallet_idx >= 0:
                self.from_wallet.setCurrentIndex(wallet_idx)
                self._separate_wallets()
        return True

    def focus_first(self):
        self.asset.setFocus()

    def reset(self):
        super().reset()
        self.fee_in_kind.setChecked(True)

    def _perform(self) -> FormResult:
        asset = self.asset.currentText()
        if not asset:
            return FormResult(REFUSED, NO_HOLDING)
        qty = decimal_from_field(self.qty.text(), "Quantity")
        fee = self._optional_decimal(self.fee, "Network fee")
        source, target = self.from_wallet.currentText(), self.to_wallet.currentText()
        if not source or not target:
            return FormResult(REFUSED, NO_WALLET)
        if source == target:
            return FormResult(REFUSED, "From and To wallets must differ.")
        in_kind = self.fee_in_kind.isChecked()
        if fee > ZERO and not in_kind:
            return FormResult(
                REFUSED, "A fee paid in cash isn't recorded by Transfer. Enter 0 here (or tick 'paid in-kind') "
                         "and record the cash fee as a separate expense.")
        for wallet in (source, target):
            if self.engine.get_holding(asset, wallet) is None:
                return FormResult(REFUSED, f"There is no {asset} holding in '{wallet}' yet. "
                                           f"Add one first, then record the transfer.")
        return _from_engine(self.engine.transfer(asset, self._date_text(self.date), qty, source, target,
                                                 network_fee=fee, fee_paid_from_holding=in_kind))


class CryptoRewardForm(ActionForm):
    """Crypto received for free: staking, a protocol reward or an airdrop."""
    title = "Record Staking / Reward Income"
    caption = "Record Income"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        base = engine.gl.base_currency if engine is not None else ""
        self._note("Recorded as income at fair market value on the date the units were received, and that value "
                   "becomes the cost of the new units. The CRA generally treats staking rewards as income when "
                   "they are credited to you, valued in Canadian dollars by a reasonable method. For airdrops it "
                   "hasn't published a specific position; this app records them the same way, so check with a "
                   "tax professional if one applies to you. Leave the value blank to use your imported price "
                   "history (you'll be asked to confirm the price).")
        self.asset = self._position_combo("Asset:")
        self.date = self._date_edit("Date received:")
        self.kind = self._combo()
        self._form.addRow("Type:", self.kind)
        self.kind.addItems(list(VALID_REWARD_KINDS))
        self.qty = self._entry("Quantity received:")
        self.fmv = self._entry(f"FMV per unit ({base}):" if base else "FMV per unit:")

    def submit(self, confirmed: bool = False) -> FormResult:
        return self._guard(lambda: self._record(confirmed))

    def _perform(self) -> FormResult:
        return self._record(False)

    def _record(self, confirmed: bool) -> FormResult:
        asset, wallet = self._position_of(self.asset)
        if not asset:
            return FormResult(REFUSED, NO_HOLDING)
        qty = decimal_from_field(self.qty.text(), "Quantity")
        date = self._date_text(self.date)
        fmv_text = self.fmv.text().strip()
        currency = None
        if fmv_text:
            fmv = decimal_from_field(fmv_text, "FMV per unit")
        else:
            point = self._latest_price(asset, date)
            if point is None:
                return FormResult(
                    REFUSED, f"No price for {asset} on or before {date}. Enter the fair market value per unit, "
                             f"or import price history first.", title="No price on file")
            fmv, currency = point["price"], point.get("currency")
            base = self.engine.gl.base_currency
            if currency and currency != base and self.engine.gl.get_fx_rate(currency, base, date) is None:
                return FormResult(
                    REFUSED, f"The latest {asset} price on file is in {currency}, and there's no {currency} to "
                             f"{base} exchange rate on file for {date}. Enter the fair market value per unit in "
                             f"{base} instead.", title="No exchange rate")
            if not confirmed:
                quoted = f"{fmv} {currency}" if currency else f"{fmv}"
                note = ("" if currency else f"\n\nThe price was saved without a currency, so it is taken to be "
                                            f"in {self.engine.gl.base_currency}.")
                return FormResult(
                    CONFIRM,
                    f"No FMV entered. Use {quoted} per unit, the latest {asset} price on file "
                    f"({point['date']}, source: {point['source']})?\n\nThis sets both the income recorded and "
                    f"the cost basis of the received units.{note}", title="Confirm price")
        return _from_engine(self.engine.record_staking_reward(
            asset, wallet, date, qty, fmv, kind=self.kind.currentText(), currency=currency))

    def _latest_price(self, asset: str, date: str):
        """The latest stored price on or before `date`, with its date, source
        and currency, so the person can see exactly what is being proposed."""
        history = [p for p in price_history.get_price_history(self.engine.gl, asset) if p["date"] <= date]
        return history[-1] if history else None


class CryptoUndoForm(ActionForm):
    title = "Undo Last Crypto Transaction"
    caption = "Void Most Recent Transaction"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self._note("Reverses the most recent buy, sell or reward for the selected holding, in order. Transfers "
                   "can't be undone automatically yet: record an offsetting transfer instead.")
        self.asset = self._position_combo("Holding:")

    def _perform(self) -> FormResult:
        asset, wallet = self._position_of(self.asset)
        if not asset:
            return FormResult(REFUSED, NO_HOLDING)
        return _from_engine(self.engine.void_last_transaction(asset, wallet))


class CryptoAddWalletForm(ActionForm):
    title = "Add Wallet / Exchange Account"
    caption = "Add Wallet"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self._note("A place you keep crypto: a wallet you control or an account at an exchange. Each asset in "
                   "each wallet has its own lots, so cost is tracked per wallet. The kind is a label only.")
        self.name = self._entry("Name:")
        self.kind = self._combo()
        self._form.addRow("Kind:", self.kind)
        self.kind.addItems(["wallet", "exchange_account"])

    def focus_first(self):
        self.name.setFocus()

    def _perform(self) -> FormResult:
        name = self.name.text().strip()
        if not name:
            raise ValueError("Wallet name is required.")
        return _from_engine(self.engine.add_wallet(name, kind=self.kind.currentText()))


class _WalletChoice(ActionForm):
    """A form that needs a wallet picked, starting on the selected holding's."""

    def preselect(self, symbol, account=None) -> bool:
        idx = self.wallet.findText(account or "")
        if idx < 0:
            return False
        self.wallet.setCurrentIndex(idx)
        return True


class CryptoAddHoldingForm(_WalletChoice):
    title = "Add Crypto Holding"
    caption = "Add Holding"

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self.asset = self._entry("Asset (e.g. BTC):")
        self.wallet = self._account_combo("Wallet:")
        self.account_name = self._entry("Account name:", placeholder="Blank = auto (Crypto: ASSET (wallet))")
        self.report_line = self._combo()
        self._form.addRow("Report line:", self.report_line)
        self.report_line.addItems(report_lines_for("Digital Assets"))
        self.method = self._combo()
        self._form.addRow("Cost-basis method:", self.method)
        self.method.addItems(CRYPTO_COST_METHODS)
        self.set_account_names(_wallet_names(engine))

    def focus_first(self):
        self.asset.setFocus()

    def _perform(self) -> FormResult:
        asset = self.asset.text().strip().upper()
        if not asset:
            raise ValueError("Asset is required.")
        wallet = self.wallet.currentText()
        if not wallet:
            return FormResult(REFUSED, NO_WALLET, title="No wallet")
        account_name = self.account_name.text().strip() or f"Crypto: {asset} ({wallet})"
        return _from_engine(self.engine.add_holding(
            asset, wallet, account_name, self.report_line.currentText(),
            cost_basis_method=self.method.currentText()))


class CryptoImportSettings(NamedTuple):
    wallet: str
    cash_account: str
    report_line: str
    method: str


class CryptoImportSettingsForm(_WalletChoice):
    """The choices that go with a crypto CSV import. Like the investment one it
    makes no engine call: submit() checks an import can go ahead and
    settings() returns what to import with."""
    title = "Import Crypto Transactions CSV"
    caption = "Import CSV..."

    def __init__(self, engine, **kwargs):
        super().__init__(engine, **kwargs)
        self._note("Works with any exchange export -- you'll map its columns after picking the file. All rows in "
                   "one import go into the single wallet or exchange account chosen below. Unseen assets are "
                   "added as new holdings using the settings below. Transfer rows can't be imported (a single "
                   "row has no counterpart wallet): use Transfer for those.")
        self.wallet = self._account_combo("Wallet/exchange account:")
        self.cash = self._cash_combo()
        self.report_line = self._combo()
        self._form.addRow("New-holding report line:", self.report_line)
        self.report_line.addItems(report_lines_for("Digital Assets"))
        self.method = self._combo()
        self._form.addRow("New-holding cost method:", self.method)
        self.method.addItems(CRYPTO_COST_METHODS)
        self.set_account_names(_wallet_names(engine))

    def _perform(self) -> FormResult:
        if not self.wallet.currentText():
            return FormResult(REFUSED, "Add a wallet/exchange account first.", title="No wallet")
        if not self.cash.currentText():
            return FormResult(REFUSED, "Add a cash/asset account first.", title="No cash account")
        return FormResult(OK)

    def reset(self):
        pass

    def settings(self) -> CryptoImportSettings:
        return CryptoImportSettings(self.wallet.currentText(), self.cash.currentText(),
                                    self.report_line.currentText(), self.method.currentText())


__all__ = [
    "ActionForm", "BuyForm", "SellForm", "IncomeForm", "DripForm", "SplitForm", "UndoForm", "AddHoldingForm",
    "HoldingSettingsForm", "BrokerageAccountForm", "AffiliatedPurchaseForm", "ImportSettingsForm",
    "ImportSettings", "LotPickerDialog", "FormResult", "NO_HOLDING",
    "CryptoBuyForm", "CryptoSellForm", "CryptoTransferForm", "CryptoRewardForm", "CryptoUndoForm",
    "CryptoAddWalletForm", "CryptoAddHoldingForm", "CryptoImportSettingsForm", "CryptoImportSettings",
    "OK", "INVALID", "REFUSED", "CANCELLED", "CONFIRM", "NO_CHANGE",
]
