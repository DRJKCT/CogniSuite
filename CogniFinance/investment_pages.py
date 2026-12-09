# investment_pages.py
# For CogniFinance -- the read-only investment views (holdings, realized
# gains, distributions, superficial losses and affiliated purchases), shared by
# the Pro and Simple Investments screens.
#
# Why it exists: each screen filled its own tables from the engine, with its own
# columns, wording and tooltips, and Simple had fallen behind (no market value,
# no lot detail, no distributions history, no superficial losses). What a table
# SAYS now comes from the Qt-free row builders in investment_support.py; what a
# page adds is the widgets, the filters and the buttons around them. A screen
# decides only which columns it shows (the column presets below), where the page
# sits, and how it styles it.
#
# Conventions:
#   * A page owns its table(s), a one-line footer and any filter or button that
#     belongs to it. refresh() re-reads the engine; nothing is cached.
#   * Pages never style themselves: no colours except the semantic ones for
#     gains, losses and status (QTableWidgetItem foregrounds), no fonts. The
#     footer is a QLabel named "Muted" for the host's stylesheet to find.
#   * A page that changes data (applying a superficial loss, recording or
#     removing an affiliated purchase) emits data_changed afterwards and leaves
#     refreshing everything else, and telling the rest of the app, to its host.

import logging
from typing import Callable, List, NamedTuple, Optional, Sequence

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QLineEdit, QCheckBox, QPushButton, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView, QMessageBox, QFileDialog, QDialog,
)

import investment_support as IS
import portfolio_valuation
from investment_forms import AffiliatedPurchaseForm
from investment_support import CANCELLED, INVALID, run_with_confirmation

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------
# Column presets: (key in the row builder's output, header text)
# ---------------------------------------------------------------------

class Column(NamedTuple):
    key: str
    header: str


HOLDINGS_FULL = (
    Column("symbol", "Symbol"), Column("account", "Account"), Column("qty", "Qty Held"),
    Column("avg_cost", "Avg Cost/Unit"), Column("cost_basis", "Cost Basis"), Column("last_price", "Last Price"),
    Column("price_date", "Price Date"), Column("market_value", "Market Value"), Column("unrealized", "Unrealized"),
    Column("unrealized_pct", "Unrealized %"), Column("method", "Method"), Column("tax_status", "Tax Status"),
)
HOLDINGS_COMPACT = (
    Column("symbol", "Symbol"), Column("account", "Account"), Column("qty", "Qty Held"),
    Column("avg_cost", "Avg Cost/Unit"), Column("cost_basis", "Cost Basis"), Column("last_price", "Last Price"),
    Column("market_value", "Market Value"), Column("unrealized", "Unrealized"), Column("method", "Method"),
    Column("tax_status", "Tax Status"),
)

REALIZED_FULL = (
    Column("symbol", "Symbol"), Column("account", "Account"), Column("acquired", "Acquired"),
    Column("sold", "Sold"), Column("quantity", "Quantity"), Column("cost_basis", "Cost Basis"),
    Column("proceeds", "Proceeds"), Column("gain", "Realized Gain"),
)
REALIZED_COMPACT = (
    Column("symbol", "Symbol"), Column("account", "Account"), Column("acquired", "Acquired"),
    Column("sold", "Sold"), Column("quantity", "Quantity"), Column("cost_basis", "Cost Basis"),
    Column("gain", "Realized Gain"),
)

DISTRIBUTIONS_FULL = (
    Column("date", "Date"), Column("symbol", "Symbol"), Column("account", "Account"), Column("type", "Type"),
    Column("gross", "Gross"), Column("withholding", "Withholding"), Column("net", "Net"),
    Column("basis_reduction", "Basis Reduction"), Column("gain", "Gain"),
)

SUPERFICIAL_FULL = (
    Column("sold", "Sold"), Column("symbol", "Symbol"), Column("account", "Account"), Column("loss", "Loss"),
    Column("counts", "Sold / Bought / Held"), Column("denied", "Denied"), Column("added", "Added to Cost Base"),
    Column("pending", "Still to Add"), Column("permanent", "Permanently Denied"), Column("status", "Status"),
)

CRYPTO_HOLDINGS_FULL = (
    Column("asset", "Asset"), Column("wallet", "Wallet"), Column("qty", "Qty Held"),
    Column("avg_cost", "Avg Cost/Unit"), Column("cost_basis", "Cost Basis"), Column("last_price", "Last Price"),
    Column("price_date", "Price Date"), Column("market_value", "Market Value"), Column("unrealized", "Unrealized"),
    Column("unrealized_pct", "Unrealized %"), Column("method", "Method"),
)
CRYPTO_HOLDINGS_COMPACT = (
    Column("asset", "Asset"), Column("wallet", "Wallet"), Column("qty", "Qty Held"),
    Column("avg_cost", "Avg Cost/Unit"), Column("cost_basis", "Cost Basis"), Column("last_price", "Last Price"),
    Column("market_value", "Market Value"), Column("unrealized", "Unrealized"), Column("method", "Method"),
)
CRYPTO_REALIZED_FULL = (
    Column("asset", "Asset"), Column("wallet", "Wallet"), Column("date", "Date"), Column("quantity", "Quantity"),
    Column("cost_basis", "Cost Basis"), Column("proceeds", "Proceeds"), Column("gain", "Realized Gain"),
)
CRYPTO_REALIZED_COMPACT = (
    Column("asset", "Asset"), Column("wallet", "Wallet"), Column("date", "Date"), Column("quantity", "Quantity"),
    Column("cost_basis", "Cost Basis"), Column("gain", "Realized Gain"),
)

LOTS_COLUMNS = (
    Column("acquired", "Acquired"), Column("quantity", "Open Qty"), Column("cost_unit", "Cost/Unit"),
    Column("cost_basis", "Cost Basis"),
)

# A narrow card can't fit ten columns: the counts and where the denied loss goes
# stay available as the status cell's tooltip.
SUPERFICIAL_COMPACT = (
    Column("sold", "Sold"), Column("symbol", "Symbol"), Column("loss", "Loss"), Column("denied", "Denied"),
    Column("pending", "Still to Add"), Column("status", "Status"),
)

AFFILIATED_COLUMNS = (
    Column("date", "Date"), Column("symbol", "Symbol"), Column("units", "Units"), Column("note", "Note"),
)

_TONE_COLOURS = {
    IS.TONE_STALE: Qt.GlobalColor.darkYellow,
    IS.TONE_GAIN: Qt.GlobalColor.darkGreen,
    IS.TONE_LOSS: Qt.GlobalColor.red,
    IS.TONE_MUTED: Qt.GlobalColor.gray,
    IS.TONE_PENDING: Qt.GlobalColor.darkYellow,
    IS.TONE_DONE: Qt.GlobalColor.darkGreen,
    IS.TONE_REVIEW: Qt.GlobalColor.red,
}


# ---------------------------------------------------------------------
# Table helpers
# ---------------------------------------------------------------------

def make_table(columns: Sequence[Column], compact: bool = False, select_rows: bool = False,
               single: bool = False) -> QTableWidget:
    table = QTableWidget(0, len(columns))
    table.setHorizontalHeaderLabels([c.header for c in columns])
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    if select_rows or compact:
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    if single:
        table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    if compact:
        table.verticalHeader().setVisible(False)
    return table


def fill_table(table: QTableWidget, columns: Sequence[Column], rows: List[dict]):
    """Write row-builder output into a table. A cell's tone becomes a text
    colour, its tooltip a tooltip, and a row's "_key" goes on the first cell as
    UserRole data (for selection-driven actions)."""
    table.setRowCount(len(rows))
    for r, row in enumerate(rows):
        for c, column in enumerate(columns):
            cell = row[column.key]
            item = QTableWidgetItem(cell.text)
            if cell.tooltip:
                item.setToolTip(cell.tooltip)
            if cell.tone is not None:
                item.setForeground(_TONE_COLOURS[cell.tone])
            if c == 0 and "_key" in row:
                item.setData(Qt.ItemDataRole.UserRole, row["_key"])
            table.setItem(r, c, item)


def selected_key(table: QTableWidget):
    """The "_key" of the selected row, or None."""
    rows = table.selectionModel().selectedRows()
    if not rows:
        return None
    item = table.item(rows[0].row(), 0)
    return item.data(Qt.ItemDataRole.UserRole) if item else None


def _footer() -> QLabel:
    label = QLabel()
    label.setObjectName("Muted")
    label.setWordWrap(True)
    return label


class _Page(QWidget):
    """Common shape: an engine (replaceable), a ledger and refresh()."""

    def __init__(self, gl, engine, parent=None):
        super().__init__(parent)
        self.gl = gl
        self.engine = engine

    def bind(self, gl, engine):
        """Point the page at a ledger and engine (a screen rebinds after the
        ledger is replaced, e.g. on unlock)."""
        self.gl = gl
        self.engine = engine

    def refresh(self):
        raise NotImplementedError


# ---------------------------------------------------------------------
# Holdings
# ---------------------------------------------------------------------

class HoldingsPage(_Page):
    """Every position with its cost, price, market value and unrealized gain,
    and a one-line portfolio total. Emits holding_selected(symbol) when the
    person picks a row (not when the page re-selects one after a refresh)."""

    holding_selected = pyqtSignal(str)             # the symbol of the row the person picked
    position_selected = pyqtSignal(str, str)       # its symbol and brokerage account

    _ACCOUNT_KEY = "account"                       # the column that says where the position lives

    def __init__(self, gl, engine, columns: Sequence[Column] = HOLDINGS_FULL, compact: bool = False, parent=None):
        super().__init__(gl, engine, parent)
        self.columns = tuple(columns)
        self._rebuilding = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.table = make_table(self.columns, compact=compact, select_rows=True)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self.table)
        self.total_label = _footer()
        layout.addWidget(self.total_label)

    def refresh(self):
        if self.engine is None:
            return
        valuation = portfolio_valuation.value_holdings(self.gl, self.engine.get_holdings_summary())
        base = self.gl.base_currency
        self._rebuilding = True
        try:
            fill_table(self.table, self.columns, [IS.holdings_row(r, base) for r in valuation["rows"]])
        finally:
            self._rebuilding = False
        self.total_label.setText(IS.valuation_total_text(valuation["totals"], len(valuation["rows"])))

    # ----- selection -----

    def _symbol_at(self, row: int) -> Optional[str]:
        item = self.table.item(row, 0)
        return item.text() if item is not None else None

    def _account_at(self, row: int) -> Optional[str]:
        column = next((i for i, c in enumerate(self.columns) if c.key == self._ACCOUNT_KEY), None)
        item = self.table.item(row, column) if column is not None else None
        return item.text() if item is not None else None

    def _on_selection_changed(self):
        if self._rebuilding:
            return
        rows = self.table.selectionModel().selectedRows()
        if rows:
            symbol = self._symbol_at(rows[0].row())
            if symbol is not None:
                self.holding_selected.emit(symbol)
                self.position_selected.emit(symbol, self._account_at(rows[0].row()) or "")

    def selected_position(self):
        """(symbol, brokerage account) of the selected row, or None."""
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        return self._symbol_at(rows[0].row()), self._account_at(rows[0].row())

    def selected_symbol(self) -> Optional[str]:
        rows = self.table.selectionModel().selectedRows()
        return self._symbol_at(rows[0].row()) if rows else None

    def restore_selection(self, stored: Optional[str], account: Optional[str] = None) -> Optional[str]:
        """Re-select the row for `stored` (and `account`, when given) after a
        refresh, falling back to the first row, without announcing it; returns the
        symbol now selected (None when empty)."""
        count = self.table.rowCount()
        target = -1
        for r in range(count):
            if self._symbol_at(r) == stored and (account is None or self._account_at(r) == account):
                target = r
                break
        if target < 0 and count:
            target = 0
        self._rebuilding = True
        try:
            if target >= 0:
                self.table.selectRow(target)
            else:
                self.table.clearSelection()
        finally:
            self._rebuilding = False
        return self._symbol_at(target) if target >= 0 else None


# ---------------------------------------------------------------------
# Open lots of one holding
# ---------------------------------------------------------------------

class LotsPage(_Page):
    """The open lots of one position: when each was acquired, how much is left
    and what it cost. Point it at a position with show_position(); it reads the
    engine fresh on every refresh."""

    def __init__(self, gl, engine, compact: bool = False, parent=None):
        super().__init__(gl, engine, parent)
        self._position = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.title_label = QLabel("Open lots")
        layout.addWidget(self.title_label)
        self.table = make_table(LOTS_COLUMNS, compact=compact)
        layout.addWidget(self.table)
        self.total_label = _footer()
        layout.addWidget(self.total_label)
        self.refresh()

    def show_position(self, symbol: Optional[str], account: Optional[str] = None):
        self._position = (symbol, account) if symbol else None
        self.refresh()

    def refresh(self):
        if self._position is None or self.engine is None:
            self.title_label.setText("Open lots")
            fill_table(self.table, LOTS_COLUMNS, [])
            self.total_label.setText("Select a holding to see its open lots.")
            return
        symbol, account = self._position
        try:
            lots = sorted(self.engine.get_open_lots(symbol, account),
                          key=lambda l: (l.date_acquired, int(l.id) if str(l.id).isdigit() else -1))
            holding = self.engine.get_holding(symbol, account)
        except ValueError:                       # the holding has gone
            lots, holding = [], None
        pooled = holding is not None and holding.cost_basis_method == "ACB"
        self.title_label.setText(f"Open lots \u2014 {symbol}" + (f" [{account}]" if account else ""))
        fill_table(self.table, LOTS_COLUMNS, [IS.lot_row(l, pooled=pooled) for l in lots])
        self.total_label.setText(IS.lots_footer(lots))


# ---------------------------------------------------------------------
# Realized gains
# ---------------------------------------------------------------------

class RealizedPage(_Page):
    """Realized gains and losses with a sold-date range, a sheltered-account
    switch and an export of one row per lot sold. `money` formats the total in
    the footer (a screen may format money its own way)."""

    def __init__(self, gl, engine, columns: Sequence[Column] = REALIZED_FULL, compact: bool = False,
                 money: Callable = str, parent=None):
        super().__init__(gl, engine, parent)
        self.columns = tuple(columns)
        self._money = money
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        row = QHBoxLayout()
        self.date_from = QLineEdit()
        self.date_from.setPlaceholderText("YYYY-MM-DD")
        self.date_to = QLineEdit()
        self.date_to.setPlaceholderText("YYYY-MM-DD")
        for edit in (self.date_from, self.date_to):
            edit.setMaximumWidth(110)
            edit.editingFinished.connect(self.refresh)
        self.include_sheltered = QCheckBox("Include sheltered accounts")
        self.include_sheltered.setChecked(True)
        self.include_sheltered.toggled.connect(self.refresh)
        self.export_button = QPushButton("Export Lots CSV...")
        self.export_button.setObjectName("SecondaryButton")
        self.export_button.setToolTip("One row per lot sold (acquired date, days held, cost, proceeds, gain) "
                                      "for whatever the filters currently show.")
        self.export_button.clicked.connect(self.export)
        row.addWidget(QLabel("Sold from:"))
        row.addWidget(self.date_from)
        row.addWidget(QLabel("to:"))
        row.addWidget(self.date_to)
        row.addWidget(self.include_sheltered)
        row.addStretch()
        row.addWidget(self.export_button)
        layout.addLayout(row)

        self.table = make_table(self.columns, compact=compact)
        layout.addWidget(self.table)
        self.total_label = _footer()
        layout.addWidget(self.total_label)

    def filters(self):
        """(start, end, taxable_only). A date that doesn't parse is ignored
        (and outlined red) rather than silently filtering on junk."""
        def parse(edit: QLineEdit) -> Optional[str]:
            text = edit.text().strip()
            value = IS.parse_iso_date(text)
            edit.setStyleSheet("border: 1px solid #b00020;" if (text and value is None) else "")
            return value
        return parse(self.date_from), parse(self.date_to), not self.include_sheltered.isChecked()

    def refresh(self):
        if self.engine is None:
            return
        start, end, taxable_only = self.filters()
        realized = self.engine.get_realized_gains(start, end, taxable_only=taxable_only, include_lots=True)
        fill_table(self.table, self.columns, [IS.realized_row(r) for r in realized])
        self.total_label.setText(IS.realized_footer(realized, self._money))

    def export(self):
        start, end, taxable_only = self.filters()
        path, _ = QFileDialog.getSaveFileName(self, "Export realized lots", "realized_lots.csv", "CSV Files (*.csv)")
        if not path:
            return
        try:
            count = self.engine.export_realized_lots_csv(path, start, end, taxable_only)
        except OSError as e:
            QMessageBox.warning(self, "Export failed", f"Could not write the file:\n{e}")
            return
        QMessageBox.information(self, "Exported", f"Wrote {count} row(s) to {path}.")


# ---------------------------------------------------------------------
# Distributions
# ---------------------------------------------------------------------

class DistributionsPage(_Page):
    """Every distribution and income entry, newest first, with a total line."""

    def __init__(self, gl, engine, columns: Sequence[Column] = DISTRIBUTIONS_FULL, compact: bool = False, parent=None):
        super().__init__(gl, engine, parent)
        self.columns = tuple(columns)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.table = make_table(self.columns, compact=compact)
        layout.addWidget(self.table)
        self.total_label = _footer()
        layout.addWidget(self.total_label)

    def refresh(self):
        if self.engine is None:
            return
        rows = list(reversed(self.engine.get_distributions()))
        fill_table(self.table, self.columns, [IS.distribution_row(d) for d in rows])
        self.total_label.setText(IS.distributions_footer(rows))


# ---------------------------------------------------------------------
# Tax: superficial losses and affiliated purchases
# ---------------------------------------------------------------------

SUPERFICIAL_NOTE = (
    "A capital loss is denied (a \"superficial loss\") when you, your spouse, or a corporation you control "
    "bought the same security from 30 days before to 30 days after the sale and still held it 30 days "
    "later. Denied losses are added to the cost base of the replacement shares; if those are in a "
    "TFSA/RRSP-style account, or belong to your spouse, the loss is simply lost. Dates should be "
    "settlement dates, and the rule only knows about accounts recorded here."
)


class SuperficialPage(_Page):
    """Superficial losses found in the sales history, and the button that adds
    a denied loss to the cost base of its replacement units. A NEW loss needing
    attention is announced once (never for ones already there at start-up)."""

    data_changed = pyqtSignal()

    def __init__(self, gl, engine, columns: Sequence[Column] = SUPERFICIAL_FULL, compact: bool = False, parent=None):
        super().__init__(gl, engine, parent)
        self.columns = tuple(columns)
        self._rows: List[dict] = []
        self._seen = None            # None until the first refresh, so start-up never pops a message
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        note = QLabel(SUPERFICIAL_NOTE)
        note.setWordWrap(True)
        note.setObjectName("Muted")
        layout.addWidget(note)
        self.table = make_table(self.columns, compact=compact, select_rows=True, single=True)
        layout.addWidget(self.table)
        row = QHBoxLayout()
        self.label = QLabel()
        row.addWidget(self.label)
        row.addStretch()
        self.apply_button = QPushButton("Add Denied Loss to Cost Base")
        self.apply_button.setObjectName("SecondaryButton")
        self.apply_button.setToolTip("Adds the loss still to add to the cost base of the replacement shares in your "
                                     "taxable positions (undoable). Select a row first.")
        self.apply_button.clicked.connect(self.apply_selected)
        row.addWidget(self.apply_button)
        layout.addLayout(row)

    def refresh(self):
        if self.engine is None:
            return
        rows = self.engine.analyze_superficial_losses()
        self._rows = rows
        fill_table(self.table, self.columns, [IS.superficial_row(r) for r in rows])
        self.label.setText(IS.superficial_footer(rows))
        if self._seen is not None:
            message = IS.new_superficial_message(rows, self._seen)
            if message:
                QMessageBox.information(self, "Superficial loss", message)
        self._seen = IS.superficial_attention_keys(rows)

    def apply_selected(self):
        realized_id = selected_key(self.table)
        if realized_id is None:
            QMessageBox.information(self, "Nothing selected", "Select a superficial loss in the table first.")
            return
        result = run_with_confirmation(
            lambda confirmed: IS.apply_superficial_loss(self.engine, self._rows, realized_id, confirmed),
            lambda title, text: QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes)
        if result.outcome == CANCELLED:
            return
        if not result.ok:
            QMessageBox.warning(self, "Failed", result.message)
            return
        self.data_changed.emit()
        QMessageBox.information(self, "Superficial loss", result.message)


class AffiliatedPage(_Page):
    """Purchases by a spouse or a corporation you control: the form that
    records one, and the list with a button to remove one."""

    data_changed = pyqtSignal()

    def __init__(self, gl, engine, themed: bool = False, compact: bool = False, parent=None):
        super().__init__(gl, engine, parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        heading = QLabel("Purchases by a spouse or a corporation you control")
        heading.setObjectName("SectionHeading")
        layout.addWidget(heading)
        self.form = AffiliatedPurchaseForm(engine, themed=themed)
        layout.addWidget(self.form)
        self.record_button = QPushButton(self.form.caption)
        self.record_button.setObjectName("SecondaryButton")
        self.record_button.clicked.connect(self.record)
        layout.addWidget(self.record_button)
        self.table = make_table(AFFILIATED_COLUMNS, compact=compact, select_rows=True, single=True)
        self.table.setMaximumHeight(110)
        layout.addWidget(self.table)
        self.remove_button = QPushButton("Remove Selected")
        self.remove_button.setObjectName("SecondaryButton")
        self.remove_button.clicked.connect(self.remove_selected)
        layout.addWidget(self.remove_button)

    def bind(self, gl, engine):
        super().bind(gl, engine)
        self.form.engine = engine

    def refresh(self):
        if self.engine is None:
            return
        self.form.engine = self.engine
        fill_table(self.table, AFFILIATED_COLUMNS,
                   [IS.affiliated_row(e) for e in self.engine.list_affiliated_acquisitions()])

    def record(self):
        result = self.form.submit()
        if result.outcome == INVALID:
            QMessageBox.warning(self, "Invalid input", result.message)
            return
        if not result.ok:
            QMessageBox.warning(self, "Failed", result.message)
            return
        self.form.reset()
        self.data_changed.emit()

    def remove_selected(self):
        acquisition_id = selected_key(self.table)
        if acquisition_id is None:
            QMessageBox.information(self, "Nothing selected", "Select a purchase to remove first.")
            return
        ok, msg = self.engine.delete_affiliated_acquisition(acquisition_id)
        if not ok:
            QMessageBox.warning(self, "Failed", msg)
            return
        self.data_changed.emit()


class TaxPage(QWidget):
    """The tax-relevant views together: superficial losses, then affiliated
    purchases. refresh() refreshes both; data_changed fires when either changes data."""

    data_changed = pyqtSignal()

    def __init__(self, gl, engine, themed: bool = False, compact: bool = False, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.superficial = SuperficialPage(gl, engine, columns=SUPERFICIAL_COMPACT if compact else SUPERFICIAL_FULL,
                                           compact=compact)
        self.affiliated = AffiliatedPage(gl, engine, themed=themed, compact=compact)
        layout.addWidget(self.superficial)
        layout.addWidget(self.affiliated)
        self.superficial.data_changed.connect(self.data_changed)
        self.affiliated.data_changed.connect(self.data_changed)

    def bind(self, gl, engine):
        self.superficial.bind(gl, engine)
        self.affiliated.bind(gl, engine)

    def apply_theme(self, is_dark: bool):
        """Pass the theme on to the themed combo boxes inside."""
        self.affiliated.form.apply_theme(is_dark)

    def refresh(self):
        self.superficial.refresh()
        self.affiliated.refresh()


# ---------------------------------------------------------------------
# A plain window for hosting a page (used where a page isn't inline)
# ---------------------------------------------------------------------

class PageWindow(QDialog):
    """A non-modal window holding one page, so a screen can offer a view
    behind a button instead of on its main surface."""

    def __init__(self, title: str, page: QWidget, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(False)
        self.resize(900, 520)
        layout = QVBoxLayout(self)
        self.page = page
        layout.addWidget(page)


# ---------------------------------------------------------------------
# Crypto
# ---------------------------------------------------------------------
# Crypto has no distributions or superficial-loss views. Its holdings are
# (asset, wallet) pairs, so the pages below reuse the investment ones with
# "asset" in the symbol's place and "wallet" in the account's.

class CryptoHoldingsPage(HoldingsPage):
    """Every (asset, wallet) holding with cost, price, market value and
    unrealized gain. A selection is announced as (asset, wallet)."""

    _ACCOUNT_KEY = "wallet"

    def __init__(self, gl, engine, columns: Sequence[Column] = CRYPTO_HOLDINGS_FULL, compact: bool = False,
                 parent=None):
        super().__init__(gl, engine, columns, compact, parent)

    def refresh(self):
        if self.engine is None:
            return
        valuation = portfolio_valuation.value_holdings(self.gl, self.engine.get_holdings_summary(),
                                                       symbol_key="asset")
        base = self.gl.base_currency
        self._rebuilding = True
        try:
            fill_table(self.table, self.columns, [IS.crypto_holdings_row(r, base) for r in valuation["rows"]])
        finally:
            self._rebuilding = False
        self.total_label.setText(IS.valuation_total_text(valuation["totals"], len(valuation["rows"])))

    def selected_asset(self) -> Optional[str]:
        return self.selected_symbol()


class CryptoLotsPage(LotsPage):
    """The open lots of one (asset, wallet) holding. The engines answer the same
    questions the same way, so this is the investment page pointed at crypto."""


class CryptoRealizedPage(_Page):
    """Realized gains and losses from crypto sales, including units paid as an
    in-kind network fee, with a sold-date range."""

    def __init__(self, gl, engine, columns: Sequence[Column] = CRYPTO_REALIZED_FULL, compact: bool = False,
                 money: Callable = str, parent=None):
        super().__init__(gl, engine, parent)
        self.columns = tuple(columns)
        self._money = money
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.date_from = QLineEdit()
        self.date_from.setPlaceholderText("YYYY-MM-DD")
        self.date_to = QLineEdit()
        self.date_to.setPlaceholderText("YYYY-MM-DD")
        for edit in (self.date_from, self.date_to):
            edit.setMaximumWidth(110)
            edit.editingFinished.connect(self.refresh)
        row.addWidget(QLabel("Sold from:"))
        row.addWidget(self.date_from)
        row.addWidget(QLabel("to:"))
        row.addWidget(self.date_to)
        row.addStretch()
        layout.addLayout(row)
        self.table = make_table(self.columns, compact=compact)
        layout.addWidget(self.table)
        self.total_label = _footer()
        layout.addWidget(self.total_label)

    def filters(self):
        """(start, end). A date that doesn't parse is ignored (and outlined red)."""
        def parse(edit: QLineEdit) -> Optional[str]:
            text = edit.text().strip()
            value = IS.parse_iso_date(text)
            edit.setStyleSheet("border: 1px solid #b00020;" if (text and value is None) else "")
            return value
        return parse(self.date_from), parse(self.date_to)

    def refresh(self):
        if self.engine is None:
            return
        start, end = self.filters()
        realized = self.engine.get_realized_gains(start, end)
        fill_table(self.table, self.columns, [IS.crypto_realized_row(r) for r in realized])
        self.total_label.setText(IS.crypto_realized_footer(realized, self._money))
