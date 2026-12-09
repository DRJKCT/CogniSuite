# investments_tab.py
# For CogniFinance -- the "Investments & Crypto" tab.
#
# One shared tab, split internally into two sub-tabs, each calling its
# own engine -- avoids a single tab file becoming a dumping ground
# where investment and crypto logic tangle together (see the planning
# brief's UI-structure decision).
#
# NOTE ON INTEGRATION: this file follows the constructor/signal
# convention observed in ui_main.py (a tab takes `gl` and exposes a
# `data_modified` pyqtSignal that the main window connects to
# `_refresh_all_data`, the same way BudgetsTab and AddEditTab do). I
# did not have ui_helpers.py / transaction_dialogs.py available, so
# this uses plain Qt widgets throughout rather than the app's shared
# `money_item`/`create_account_combo` helpers -- swapping those in
# where they exist would make this look more consistent with the rest
# of the app and is a reasonable follow-up, not required for this to
# work.

import logging
from decimal import Decimal
from typing import List, Optional

from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFormLayout, QGroupBox, QDialog, QFrame, QScrollArea, QSplitter,
    QLabel, QLineEdit, QComboBox, QPushButton, QDateEdit, QCheckBox,
    QTableWidget, QTableWidgetItem, QHeaderView, QMessageBox,
    QTabWidget, QAbstractItemView,
)
from PyQt6.QtCore import Qt, pyqtSignal

from investment_engine import InvestmentEngine
from schema_migrations import MigrationError
from crypto_engine import CryptoEngine
from investment_import_manager import InvestmentImportManager
from investment_forms import (
    ActionForm, BuyForm, SellForm, IncomeForm, DripForm, SplitForm, UndoForm, AddHoldingForm,
    HoldingSettingsForm, BrokerageAccountForm, ImportSettingsForm,
    CryptoBuyForm, CryptoSellForm, CryptoTransferForm, CryptoRewardForm, CryptoUndoForm, CryptoAddWalletForm,
    CryptoAddHoldingForm, CryptoImportSettingsForm,
    INVALID, CANCELLED, NO_CHANGE, LotPickerDialog,    # LotPickerDialog: re-exported, it moved to investment_forms
)
from price_refresh_panel import PriceRefreshPanel, NetworkCallLogDialog    # re-exported, they moved
from investment_pages import (
    HoldingsPage, LotsPage, RealizedPage, DistributionsPage, TaxPage,
    HOLDINGS_FULL, REALIZED_FULL,
    CryptoHoldingsPage, CryptoLotsPage, CryptoRealizedPage, CRYPTO_HOLDINGS_FULL, CRYPTO_REALIZED_FULL,
)
from investment_dialogs import make_dialog
from investment_support import (
    decimal_from_field as _decimal_from_field, report_lines_for as _report_lines_for,
    valuation_cells, valuation_total_text as _valuation_total_text, run_with_confirmation,
    TONE_STALE, TONE_GAIN, TONE_LOSS,
    InvestmentPosterMessages, CryptoPosterMessages, build_investment_poster, build_crypto_poster,
)

logger = logging.getLogger(__name__)

ZERO = Decimal("0.00")

# These moved out of this module (investment_forms.py, price_refresh_panel.py).
# They are still importable from here, so other files that import them from
# investments_tab keep working.
_REEXPORTED = (LotPickerDialog, NetworkCallLogDialog)

# Where THIS screen sends the person instead of a CSV row it can't post. The
# posting logic itself is shared (investment_support.py); only these sentences,
# which name controls on this screen, are Pro's own.
_INVESTMENT_POSTER_MESSAGES = InvestmentPosterMessages(
    specific_lots_sell=(
        "'{symbol}' uses specific-lot identification and a CSV can't say which lots were "
        "sold. Record this sale in the Sell box, or switch the holding to FIFO or ACB first."
    ),
)
_CRYPTO_POSTER_MESSAGES = CryptoPosterMessages(
    transfer_rows=(
        "Transfer rows aren't supported via CSV import (no counterpart "
        "wallet in a single row) -- use the Transfer form instead."
    ),
)


# =====================================================================
# Investments sub-tab
# =====================================================================

_TONE_COLOURS = {
    TONE_STALE: Qt.GlobalColor.darkYellow,
    TONE_GAIN: Qt.GlobalColor.darkGreen,
    TONE_LOSS: Qt.GlobalColor.red,
}


def _set_valuation_cells(table: QTableWidget, r: int, row: dict, base: str, first_col: int = 5):
    """Fill the five valuation cells -- Last Price, Price Date, Market Value,
    Unrealized, Unrealized % -- of one holdings row from a value_holdings()
    row. Shared by the Investments and Crypto tabs so they read the same.
    The wording lives in investment_support.valuation_cells; this only paints it."""
    for offset, cell in enumerate(valuation_cells(row, base)):
        item = QTableWidgetItem(cell.text)
        if cell.tooltip:
            item.setToolTip(cell.tooltip)
        if cell.tone is not None:
            item.setForeground(_TONE_COLOURS[cell.tone])
        table.setItem(r, first_col + offset, item)


class InvestmentsSubTab(QWidget):
    """The Investments half: a toolbar of actions over four inner tabs.

    Each toolbar button opens one shared form (investment_forms.py) in a dialog
    that closes on success and stays open, with what was typed, on a refusal.
    The tabs hold the shared read-only pages (investment_pages.py): Holdings
    (with the selected holding's open lots), Activity (realized gains and
    distributions), Tax (superficial losses and affiliated purchases) and
    Setup (brokerage accounts and per-holding settings)."""

    data_modified = pyqtSignal()

    # Secondary text in a form is a QLabel named "Muted"; this styles it.
    _FORM_BOX_STYLE = "QLabel#Muted { color: #888; font-size: 10px; } QLabel#SectionHeading { font-weight: bold; }"

    # (caption, handler name): the toolbar, in order
    TOOLBAR = (
        ("Buy", "_on_buy"), ("Sell", "_on_sell"), ("Income", "_on_dividend"), ("DRIP", "_on_drip"),
        ("Split", "_on_split"), ("Undo", "_on_void_last"), ("Add Holding", "_on_add_holding"),
        ("Import CSV...", "_on_import_csv"),
    )

    def __init__(self, gl, parent=None):
        super().__init__(parent)
        self.gl = gl
        self.engine = None
        self._action_forms: List[ActionForm] = []      # the inline forms (Setup tab), refreshed with the screen
        layout = QVBoxLayout(self)
        try:
            self.engine = InvestmentEngine(gl)
        except MigrationError as e:
            # A failed upgrade rolled back cleanly (the data is exactly as it
            # was, and a pre-upgrade backup exists). Show why, rather than
            # taking the whole app down at start-up; it retries next launch.
            logger.error(f"Investments schema upgrade failed: {e}")
            msg = QLabel(f"The Investments data could not be upgraded, so this tab is disabled.\n\n{e}")
            msg.setWordWrap(True)
            msg.setStyleSheet("color: #b00020;")
            layout.addWidget(msg)
            layout.addStretch()
            return
        self.import_manager = InvestmentImportManager(self)
        self.import_manager.data_imported.connect(self._on_csv_imported)

        layout.addLayout(self._build_toolbar())
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.tabs.addTab(self._build_holdings_tab(), "Holdings")
        self.tabs.addTab(self._build_activity_tab(), "Activity")
        self.tabs.addTab(self._build_tax_tab(), "Tax")
        self.tabs.addTab(self._build_setup_tab(), "Setup")
        self.refresh_all()

    # ---- layout ----

    def _build_toolbar(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.toolbar_buttons = {}
        for caption, handler in self.TOOLBAR:
            btn = QPushButton(caption)
            btn.clicked.connect(lambda _checked=False, name=handler: getattr(self, name)())
            row.addWidget(btn)
            self.toolbar_buttons[caption] = btn
        row.addStretch()
        return row

    def _build_holdings_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.holdings_page = HoldingsPage(self.gl, self.engine, HOLDINGS_FULL)
        self.holdings_page.total_label.setStyleSheet("font-weight: bold;")
        self.lots_page = LotsPage(self.gl, self.engine)
        self.holdings_page.position_selected.connect(self.lots_page.show_position)
        layout.addWidget(self.holdings_page, 3)
        layout.addWidget(self.lots_page, 2)
        return tab

    def _build_activity_tab(self) -> QWidget:
        splitter = QSplitter(Qt.Orientation.Vertical)
        self.realized_page = RealizedPage(self.gl, self.engine, REALIZED_FULL)
        self.dist_page = DistributionsPage(self.gl, self.engine)
        for caption, page in (("Realized Gains / Losses", self.realized_page),
                              ("Distributions & Income (newest first)", self.dist_page)):
            part = QWidget()
            part_layout = QVBoxLayout(part)
            part_layout.setContentsMargins(0, 0, 0, 0)
            part_layout.addWidget(QLabel(caption))
            part_layout.addWidget(page)
            splitter.addWidget(part)
        return splitter

    @staticmethod
    def _scrolling(content: QWidget) -> QScrollArea:
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setWidget(content)
        return area

    def _build_tax_tab(self) -> QWidget:
        self.tax_page = TaxPage(self.gl, self.engine, themed=False)
        self.tax_page.setStyleSheet(self._FORM_BOX_STYLE)        # the notes are "Muted" labels
        self.tax_page.data_changed.connect(self._on_page_data_changed)
        return self._scrolling(self.tax_page)

    def _build_setup_tab(self) -> QWidget:
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.addWidget(self._build_accounts_box())
        layout.addWidget(self._build_method_box())
        layout.addStretch()
        return self._scrolling(content)

    # ---- inline forms (Setup tab) ----
    # Brokerage accounts and per-holding settings stay inline: they show what is
    # currently set, and a person edits it in place.

    def _form_box(self, title: str, form: ActionForm) -> QGroupBox:
        box = QGroupBox(title)
        box.setStyleSheet(self._FORM_BOX_STYLE)
        layout = QVBoxLayout(box)
        layout.addWidget(form)
        btn = QPushButton(form.caption)
        btn.clicked.connect(lambda _checked=False, f=form: self._run_form(f))
        layout.addWidget(btn)
        self._action_forms.append(form)
        return box

    def _new_form(self, form_class) -> ActionForm:
        return form_class(self.engine, themed=False)       # Pro keeps plain combo boxes

    def _build_method_box(self) -> QGroupBox:
        self.settings_form = self._new_form(HoldingSettingsForm)
        box = QGroupBox("Holding Settings")
        box.setStyleSheet(self._FORM_BOX_STYLE)
        layout = QVBoxLayout(box)
        layout.addWidget(self.settings_form)
        method_btn = QPushButton(self.settings_form.caption)
        method_btn.clicked.connect(self._on_change_method)
        layout.addWidget(method_btn)
        currency_btn = QPushButton(self.settings_form.currency_caption)
        currency_btn.clicked.connect(self._on_set_price_currency)
        layout.addWidget(currency_btn)
        self._action_forms.append(self.settings_form)
        return box

    def _build_accounts_box(self) -> QGroupBox:
        self.account_form = self._new_form(BrokerageAccountForm)
        box = self._form_box("Brokerage Accounts", self.account_form)
        self.acct_existing_label = QLabel()
        self.acct_existing_label.setWordWrap(True)
        box.layout().addWidget(self.acct_existing_label)
        return box

    def _run_form(self, form: ActionForm, action=None):
        """Run an inline form's action and say what happened. An action that
        asks first (changing a method or a tax status) is put to the person
        here; nothing changes until they say yes."""
        action = action or form.submit
        result = run_with_confirmation(
            action, lambda title, text: QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes)
        if result.outcome == INVALID:
            QMessageBox.warning(self, "Invalid input", result.message)
            return
        if result.outcome == NO_CHANGE:
            QMessageBox.information(self, "No change", result.message)
            return
        if result.outcome == CANCELLED:
            return                      # said no: nothing changed
        if result.ok:
            form.reset()
        self._finish_action(result.ok, result.message)

    def _on_set_price_currency(self):
        self._run_form(self.settings_form, self.settings_form.submit_currency)

    def _on_change_method(self):
        self._run_form(self.settings_form, self.settings_form.submit_method)

    def _on_save_account(self):
        self._run_form(self.account_form)

    # ---- actions: one dialog each ----

    def _cash_account_names(self) -> List[str]:
        return sorted(name for name, acc in self.gl.accounts.items() if acc.account_type == "Asset")

    def _open_action(self, form_class) -> Optional[ActionForm]:
        """Open a shared form in a dialog, starting on the holding selected in
        the Holdings tab. Returns the form when the dialog was accepted."""
        accounts = self.engine.list_investment_accounts()
        form = form_class(self.engine, positions=self.held_positions(), show_account=len(accounts) > 1,
                          cash_names=self._cash_account_names(), themed=False)
        selected = self.holdings_page.selected_position()
        if selected:
            form.preselect(*selected)
        dialog = make_dialog(form, self, ok_text=form.caption)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        form.accepted_message = dialog.result
        return form

    def _record(self, form_class):
        """An action that records something: on success, refresh and tell the app."""
        form = self._open_action(form_class)
        if form is not None:
            self._finish_action(True, form.accepted_message)
        return form

    def _on_buy(self):
        self._record(BuyForm)

    def _on_sell(self):
        self._record(SellForm)

    def _on_dividend(self):
        self._record(IncomeForm)

    def _on_drip(self):
        self._record(DripForm)

    def _on_split(self):
        self._record(SplitForm)

    def _on_add_holding(self):
        self._record(AddHoldingForm)

    def _on_void_last(self):
        form = self._record(UndoForm)
        if form is not None:
            QMessageBox.information(self, "Undone", form.accepted_message)

    def _on_import_csv(self):
        form = self._open_action(ImportSettingsForm)
        if form is None:
            return
        brokerage, cash_account, report_line, method, dividend_type = form.settings()
        poster = build_investment_poster(
            self.engine, brokerage=brokerage, cash_account=cash_account, report_line=report_line,
            method=method, dividend_type=dividend_type, messages=_INVESTMENT_POSTER_MESSAGES,
        )

        self.import_manager.start_csv_import(poster, dialog_caption="Import Investment Transactions CSV")

    def _on_csv_imported(self):
        self.refresh_all()
        self.data_modified.emit()

    def _on_page_data_changed(self):
        """A page changed data (a superficial loss applied, an affiliated purchase
        recorded or removed): refresh everything and tell the rest of the app."""
        self.refresh_all()
        self.data_modified.emit()

    def _finish_action(self, ok: bool, msg: str):
        if ok:
            self.refresh_all()
            self.data_modified.emit()
        else:
            QMessageBox.warning(self, "Failed", msg)

    # ---- refresh ----

    def held_symbols(self) -> List[str]:
        """Unique symbols (a symbol held in two accounts is one price lookup)."""
        if self.engine is None:
            return []
        return sorted({h.symbol for h in self.engine.list_holdings()})

    def held_positions(self) -> List[tuple]:
        """(symbol, brokerage account) for every position."""
        if self.engine is None:
            return []
        return [(h.symbol, h.investment_account) for h in self.engine.list_holdings()]

    def _rebind_engines_if_needed(self) -> bool:
        """Rebuild the engine when the tab has been pointed at another ledger.

        The onboarding tour swaps ``self.gl`` for the practice ledger after the
        engine was built; the engine keeps the old ledger unless the refresh
        path notices and rebuilds it. The Simple investments tab has done this
        since unlock was added; this is the Pro half of the same rule.
        """
        if self.engine is None or getattr(self.engine, "gl", None) is self.gl:
            return False
        self.engine = InvestmentEngine(self.gl)
        for name in ("holdings_page", "lots_page", "realized_page",
                     "dist_page", "tax_page"):
            page = getattr(self, name, None)
            bind = getattr(page, "bind", None)
            if callable(bind):
                bind(self.gl, self.engine)
        return True

    def refresh_all(self):
        self._rebind_engines_if_needed()
        if self.engine is None:
            return
        accounts = self.engine.list_investment_accounts()
        account_names = [a.name for a in accounts]
        self.acct_existing_label.setText(
            "Accounts: " + ", ".join(f"{a.name} ({a.tax_status})" for a in accounts)
        )

        # Only spell out the account in the pickers once there is more than
        # one to tell apart; a single-account user sees plain symbols.
        positions = self.held_positions()
        show_account = len(accounts) > 1
        cash_names = self._cash_account_names()
        for form in self._action_forms:
            form.engine = self.engine
            form.set_choices(positions, show_account, cash_names, account_names)

        selected = self.holdings_page.selected_position()
        self.holdings_page.refresh()
        if selected:
            self.holdings_page.restore_selection(*selected)
        selected = self.holdings_page.selected_position()
        self.lots_page.show_position(*selected) if selected else self.lots_page.show_position(None)
        self.realized_page.refresh()
        self.dist_page.refresh()
        self.tax_page.refresh()


# =====================================================================
# Crypto sub-tab
# =====================================================================

class CryptoSubTab(QWidget):
    """The Crypto half: a toolbar of actions over two inner tabs.

    Like the Investments half, each toolbar button opens one shared form
    (investment_forms.py) in a dialog that closes on success and stays open, with
    what was typed, on a refusal. The tabs hold the shared pages
    (investment_pages.py): Holdings (with the selected holding's open lots) and
    Activity (realized gains and losses, which include units paid as an in-kind
    network fee). Crypto has no distributions or superficial-loss views."""

    data_modified = pyqtSignal()

    # (caption, handler name): the toolbar, in order
    TOOLBAR = (
        ("Buy", "_on_buy"), ("Sell", "_on_sell"), ("Transfer", "_on_transfer"), ("Reward", "_on_reward"),
        ("Undo", "_on_void_last"), ("Add Wallet", "_on_add_wallet"), ("Add Holding", "_on_add_holding"),
        ("Import CSV...", "_on_import_csv"),
    )

    def __init__(self, gl, parent=None):
        super().__init__(parent)
        self.gl = gl
        self.engine = CryptoEngine(gl)
        self.import_manager = InvestmentImportManager(self)
        self.import_manager.data_imported.connect(self._on_csv_imported)

        layout = QVBoxLayout(self)
        layout.addLayout(self._build_toolbar())
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)
        self.tabs.addTab(self._build_holdings_tab(), "Holdings")
        self.tabs.addTab(self._build_activity_tab(), "Activity")
        self.refresh_all()

    # ---- layout ----

    def _build_toolbar(self) -> QHBoxLayout:
        row = QHBoxLayout()
        self.toolbar_buttons = {}
        for caption, handler in self.TOOLBAR:
            btn = QPushButton(caption)
            btn.clicked.connect(lambda _checked=False, name=handler: getattr(self, name)())
            row.addWidget(btn)
            self.toolbar_buttons[caption] = btn
        row.addStretch()
        return row

    def _build_holdings_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        self.holdings_page = CryptoHoldingsPage(self.gl, self.engine, CRYPTO_HOLDINGS_FULL)
        self.holdings_page.total_label.setStyleSheet("font-weight: bold;")
        self.lots_page = CryptoLotsPage(self.gl, self.engine)
        self.holdings_page.position_selected.connect(self.lots_page.show_position)
        layout.addWidget(self.holdings_page, 3)
        layout.addWidget(self.lots_page, 2)
        return tab

    def _build_activity_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.addWidget(QLabel("Realized Gains / Losses (includes in-kind network fees)"))
        self.realized_page = CryptoRealizedPage(self.gl, self.engine, CRYPTO_REALIZED_FULL)
        layout.addWidget(self.realized_page)
        return tab

    # ---- actions: one dialog each ----

    def _cash_account_names(self) -> List[str]:
        return sorted(name for name, acc in self.gl.accounts.items() if acc.account_type == "Asset")

    def held_positions(self) -> List[tuple]:
        """(asset, wallet) for every holding."""
        wallets = {w.id: w.name for w in self.engine.list_wallets()}
        return [(h.asset, wallets.get(h.wallet_id, "?")) for h in self.engine.list_holdings()]

    def _open_action(self, form_class) -> Optional[ActionForm]:
        """Open a shared form in a dialog, starting on the holding selected in
        the Holdings tab. Returns the form when the dialog was accepted."""
        form = form_class(self.engine, positions=self.held_positions(),
                          show_account=len(self.engine.list_wallets()) > 1,
                          cash_names=self._cash_account_names(), themed=False)
        selected = self.holdings_page.selected_position()
        if selected:
            form.preselect(*selected)
        dialog = make_dialog(form, self, ok_text=form.caption)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return None
        form.accepted_message = dialog.result
        return form

    def _record(self, form_class):
        """An action that records something: on success, refresh and tell the app."""
        form = self._open_action(form_class)
        if form is not None:
            self._finish_action(True, form.accepted_message)
        return form

    def _on_add_wallet(self):
        self._record(CryptoAddWalletForm)

    def _on_add_holding(self):
        self._record(CryptoAddHoldingForm)

    def _on_buy(self):
        self._record(CryptoBuyForm)

    def _on_sell(self):
        self._record(CryptoSellForm)

    def _on_transfer(self):
        self._record(CryptoTransferForm)

    def _on_reward(self):
        self._record(CryptoRewardForm)

    def _on_void_last(self):
        form = self._record(CryptoUndoForm)
        if form is not None:
            QMessageBox.information(self, "Undone", form.accepted_message)

    def _on_import_csv(self):
        form = self._open_action(CryptoImportSettingsForm)
        if form is None:
            return
        wallet, cash_account, report_line, method = form.settings()
        poster = build_crypto_poster(
            self.engine, wallet=wallet, cash_account=cash_account, report_line=report_line,
            method=method, messages=_CRYPTO_POSTER_MESSAGES,
        )
        self.import_manager.start_csv_import(poster, dialog_caption="Import Crypto Transactions CSV")

    def _on_csv_imported(self):
        self.refresh_all()
        self.data_modified.emit()

    def _finish_action(self, ok: bool, msg: str):
        if ok:
            self.refresh_all()
            self.data_modified.emit()
        else:
            QMessageBox.warning(self, "Failed", msg)

    # ---- refresh ----

    def held_assets(self) -> List[str]:
        return sorted({h.asset for h in self.engine.list_holdings()})

    def _rebind_engines_if_needed(self) -> bool:
        """Rebuild the crypto engine when the tab has been pointed at another
        ledger; the same rule as the investments half."""
        if self.engine is None or getattr(self.engine, "gl", None) is self.gl:
            return False
        self.engine = CryptoEngine(self.gl)
        for name in ("holdings_page", "lots_page", "realized_page"):
            page = getattr(self, name, None)
            bind = getattr(page, "bind", None)
            if callable(bind):
                bind(self.gl, self.engine)
        return True

    def refresh_all(self):
        self._rebind_engines_if_needed()
        selected = self.holdings_page.selected_position()
        self.holdings_page.refresh()
        if selected:
            self.holdings_page.restore_selection(*selected)
        selected = self.holdings_page.selected_position()
        self.lots_page.show_position(*selected) if selected else self.lots_page.show_position(None)
        self.realized_page.refresh()


# =====================================================================
# Outer tab: "Investments & Crypto"
# =====================================================================

class InvestmentsAndCryptoTab(QWidget):
    """Drop-in tab for BudgetApp, following the same constructor/signal
    convention as the other tabs in ui_main.py:

        self.tab_investments = InvestmentsAndCryptoTab(self.gl)
        ...
        self.stacked_widget.addWidget(self.tab_investments)
        ...
        self.tab_investments.data_modified.connect(self._refresh_all_data)

    and add "Investments & Crypto" to the `tab_names` list passed to
    CollapsibleSidebar, in the same position.
    """

    data_modified = pyqtSignal()

    def __init__(self, gl, parent=None):
        super().__init__(parent)
        self.gl = gl

        layout = QVBoxLayout(self)

        self.sub_tabs = QTabWidget()
        self.investments_subtab = InvestmentsSubTab(gl)
        self.crypto_subtab = CryptoSubTab(gl)
        self.sub_tabs.addTab(self.investments_subtab, "Investments")
        self.sub_tabs.addTab(self.crypto_subtab, "Crypto")
        layout.addWidget(self.sub_tabs)

        self.price_panel = PriceRefreshPanel(
            gl,
            get_stock_symbols=self.investments_subtab.held_symbols,
            get_crypto_symbols=self.crypto_subtab.held_assets,
        )
        layout.addWidget(self.price_panel)

        self.investments_subtab.data_modified.connect(self.data_modified)
        self.crypto_subtab.data_modified.connect(self.data_modified)
        self.price_panel.prices_updated.connect(self._on_prices_updated)

    def _on_prices_updated(self):
        self.investments_subtab.refresh_all()
        self.crypto_subtab.refresh_all()

    def refresh(self):
        """The ledger swap and unlock paths call refresh(); delegate so the
        engine rebind runs on the way in and on the way out."""
        self.refresh_all()

    def refresh_all(self):
        """Called by _refresh_all_data() in ui_main.py, same as other
        tabs' refresh methods."""
        self.investments_subtab.refresh_all()
        self.crypto_subtab.refresh_all()
