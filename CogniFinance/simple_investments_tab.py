# simple_investments_tab.py
# For CogniFinance -- Simple Mode's Investments screen.
#
# One screen, two halves behind a segmented control (Investments / Crypto),
# built from the same card layout, fonts and palette as the other Simple
# screens (see simple_theme.py). It does the same work the Pro screen
# (investments_tab.py) does -- holdings, realized gains, brokerage accounts
# and the full set of write actions -- laid out for a non-expert reader.
#
# IMPORTANT: this module still lays out its own screen rather than embedding
# the Pro sub-tabs. That was a decision, not an oversight: it buys full control
# of the Simple layout and column set. The CSV posters and the small number /
# wording helpers are no longer copies: they live in investment_support.py and
# both screens call them. A change to a column, a field or a validation rule
# in investments_tab.py must still be mirrored here until the shared forms
# and pages arrive.
#
# Simple Mode never decides what is stored. Every figure here is the engine's
# own number; every write goes through InvestmentEngine or CryptoEngine
# exactly as Pro Mode does.

import logging
from datetime import date as _date, timedelta
from decimal import Decimal
from typing import List, Optional

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QWidget, QFrame, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel,
    QLineEdit, QPushButton, QTableWidget,
    QHeaderView, QMessageBox,
    QScrollArea, QStackedWidget, QAbstractItemView, QSizePolicy,
)

from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg as FigureCanvas
from matplotlib.figure import Figure

from investment_engine import (
    InvestmentEngine, VALID_TAX_STATUSES,
)
from schema_migrations import MigrationError
from crypto_engine import CryptoEngine
from investment_import_manager import InvestmentImportManager
import price_history
import ledger_messages
from investment_support import (
    decimal_from_field as _decimal_from_field, report_lines_for as _report_lines_for,
    save_brokerage_account, run_with_confirmation,
    InvestmentPosterMessages, CryptoPosterMessages, build_investment_poster, build_crypto_poster,
)
from investment_forms import (
    BuyForm, SellForm, IncomeForm, DripForm, SplitForm, UndoForm, ImportSettingsForm, AddHoldingForm,
    HoldingSettingsForm,
    CryptoBuyForm, CryptoSellForm, CryptoTransferForm, CryptoRewardForm, CryptoUndoForm, CryptoAddWalletForm,
    CryptoAddHoldingForm, CryptoImportSettingsForm,
)
from investment_dialogs import ActionFormCard
from investment_support import INVALID, CANCELLED, NO_CHANGE
from price_refresh_panel import PriceRefreshPanel
from investment_pages import (
    HoldingsPage, LotsPage, RealizedPage, DistributionsPage, TaxPage, HOLDINGS_COMPACT, REALIZED_COMPACT,
    CryptoHoldingsPage, CryptoLotsPage, CryptoRealizedPage, CRYPTO_HOLDINGS_COMPACT, CRYPTO_REALIZED_COMPACT,
)
from slide_card import CardHost
from themed_combo import ThemedComboBox
from simple_theme import LIGHT, DARK, fmt_money, stylesheet
from graphs import price_history_line

logger = logging.getLogger(__name__)

ZERO = Decimal("0.00")
DASH = "—"

# Price chart window. One year of daily points is the common brokerage default
# (StockCharts ships a 1-year daily chart, as does the IBKR chart lesson).
PRICE_WINDOW_DAYS = 365
CHART_MIN_HEIGHT = 300


# Where THIS screen sends the person instead of a CSV row it can't post. The
# posting logic itself is shared (investment_support.py); only these sentences,
# which name controls on this screen, are Simple's own.
_INVESTMENT_POSTER_MESSAGES = InvestmentPosterMessages(
    specific_lots_sell=(
        "'{symbol}' uses specific-lot identification and a CSV can't say which lots were "
        "sold. Record this sale with Sell instead."
    ),
)
_CRYPTO_POSTER_MESSAGES = CryptoPosterMessages(
    transfer_rows="Transfer rows aren't supported via CSV import; use the Transfer button.",
)


# ---------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------

def _themed_form(form_class, engine, positions, show_account, cash_names=()):
    return form_class(engine, positions=positions, show_account=show_account,
                      cash_names=cash_names, themed=True)


class SimpleInvestmentsTab(QWidget):
    """Simple Mode's Investments screen: one sidebar entry, a segmented
    control between the securities and crypto halves."""

    data_modified = pyqtSignal()

    def __init__(self, ledger, parent=None):
        super().__init__(parent)
        # `gl` (not just `ledger`) is the attribute name
        # ui_main._rebind_ledger_to_tabs looks for after an auto-lock/unlock.
        self.gl = ledger
        self.ledger = ledger
        self.is_dark_mode = False
        self._theme = LIGHT
        self.engine: Optional[InvestmentEngine] = None
        self.crypto_engine: Optional[CryptoEngine] = None
        self._chart_symbol: Optional[str] = None
        self._crypto_chart_symbol: Optional[str] = None
        self._rebuilding = False
        self._build()
        self.cards = CardHost(self)         # slides the action forms and extra views in over this screen
        self.refresh()

    # ------------------------------------------------------------ helpers

    def _card(self, title: str = ""):
        frame = QFrame()
        frame.setObjectName("HomeCard")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        if title:
            label = QLabel(title.upper())
            label.setObjectName("CardTitle")
            layout.addWidget(label)
        return frame, layout

    def _build_price_chart_card(self, title: str):
        """A card holding a matplotlib canvas. Returns (frame, canvas, figure).

        Mirrors the canvas setup in simple_reports_tab.py:328-333: layout
        'tight' so tick labels refit on each draw, and an Ignored/Expanding
        width policy so the canvas cooperates with its half-width cell.
        """
        card, lay = self._card(title)
        figure = Figure(figsize=(6, 4), dpi=100, layout="tight")
        canvas = FigureCanvas(figure)
        canvas.setSizePolicy(QSizePolicy.Policy.Ignored,
                             QSizePolicy.Policy.Expanding)
        canvas.setMinimumHeight(CHART_MIN_HEIGHT)
        lay.addWidget(canvas, 1)
        footer = QLabel()
        footer.setObjectName("Muted")
        footer.setWordWrap(True)
        lay.addWidget(footer)
        return card, canvas, figure, footer

    @staticmethod
    def _readonly_table(columns: List[str]) -> QTableWidget:
        table = QTableWidget(0, len(columns))
        table.setHorizontalHeaderLabels(columns)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        table.verticalHeader().setVisible(False)
        return table

    # -------------------------------------------------------------- build

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)

        page = QWidget()
        page.setObjectName("InvestmentsPage")
        scroll.setWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(16)

        title = QLabel("Investments")
        title.setObjectName("Greeting")
        layout.addWidget(title)

        seg = QHBoxLayout()
        seg.setSpacing(8)
        self.btn_investments = QPushButton("Investments")
        self.btn_crypto = QPushButton("Crypto")
        for b in (self.btn_investments, self.btn_crypto):
            b.setCheckable(True)
        self.btn_investments.clicked.connect(lambda: self._show_half(0))
        self.btn_crypto.clicked.connect(lambda: self._show_half(1))
        seg.addWidget(self.btn_investments)
        seg.addWidget(self.btn_crypto)
        seg.addStretch()
        layout.addLayout(seg)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_investments_body())
        self.stack.addWidget(self._build_crypto_body())
        layout.addWidget(self.stack)

        self.price_panel = None
        try:
            self.price_panel = PriceRefreshPanel(
                self.gl,
                get_stock_symbols=self.held_symbols,
                get_crypto_symbols=self.held_assets,
            )
            self.price_panel.prices_updated.connect(self.refresh)
            layout.addWidget(self.price_panel)
        except Exception:
            logger.exception("Simple Investments: price panel unavailable")

        layout.addStretch()
        self._show_half(0)

    def _show_half(self, index: int):
        self.stack.setCurrentIndex(index)
        self.btn_investments.setChecked(index == 0)
        self.btn_crypto.setChecked(index == 1)
        active, inactive = ((self.btn_investments, self.btn_crypto) if index == 0
                            else (self.btn_crypto, self.btn_investments))
        active.setObjectName("PrimaryButton")
        inactive.setObjectName("SecondaryButton")
        for b in (active, inactive):
            b.style().unpolish(b)
            b.style().polish(b)

    # -- investments half ------------------------------------------------
    def _build_investments_body(self) -> QWidget:
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(16)

        try:
            self.engine = InvestmentEngine(self.gl)
        except MigrationError as e:
            logger.error(f"Investments schema upgrade failed: {e}")
            card, lay = self._card("Investments unavailable")
            msg = QLabel("The Investments data could not be upgraded, so this half "
                         f"is disabled.\n\n{e}")
            msg.setWordWrap(True)
            msg.setStyleSheet("color: #b00020;")
            lay.addWidget(msg)
            col.addWidget(card)
            col.addStretch()
            return body

        self.import_manager = InvestmentImportManager(self)
        self.import_manager.data_imported.connect(self._after_change)

        card, lay = self._card("Holdings")
        self.holdings_page = HoldingsPage(self.gl, self.engine, HOLDINGS_COMPACT, compact=True)
        self.holdings_page.holding_selected.connect(self._on_holding_picked)
        lay.addWidget(self.holdings_page)
        col.addWidget(card)

        # ---- mid row: price chart (left) | Actions over Brokerage (right) ----
        mid = QHBoxLayout()
        mid.setSpacing(16)

        chart_card, self.chart_canvas, self.chart_figure, self.chart_footer = \
            self._build_price_chart_card("Price")
        mid.addWidget(chart_card, 1)

        right = QVBoxLayout()
        right.setSpacing(16)

        actions_card, actions_lay = self._card("Actions")
        grid = QGridLayout()
        grid.setSpacing(8)
        actions = (("Buy", self._on_buy), ("Sell", self._on_sell),
                   ("Income", self._on_dividend), ("DRIP", self._on_drip),
                   ("Split", self._on_split), ("Undo", self._on_undo))
        for i, (text, handler) in enumerate(actions):
            b = QPushButton(text)
            b.setObjectName("SecondaryButton")
            b.clicked.connect(handler)
            grid.addWidget(b, i // 3, i % 3)
        actions_lay.addLayout(grid)
        import_btn = QPushButton("Import CSV...")
        import_btn.setObjectName("SecondaryButton")
        import_btn.clicked.connect(self._on_import_csv)
        actions_lay.addWidget(import_btn)

        # Everything else lives behind one button; each entry slides in on a card.
        self.dist_page = DistributionsPage(self.gl, self.engine, compact=True)
        self.tax_page = TaxPage(self.gl, self.engine, themed=True, compact=True)
        self.tax_page.data_changed.connect(self._after_change)
        self.lots_page = LotsPage(self.gl, self.engine, compact=True)
        more_btn = QPushButton("More...")
        more_btn.setObjectName("SecondaryButton")
        more_btn.clicked.connect(self._on_more)
        self.more_button = more_btn
        actions_lay.addWidget(more_btn)
        right.addWidget(actions_card)

        acct_card, lay = self._card("Brokerage Accounts")
        note = QLabel("Where a holding lives. Sheltered accounts (TFSA, RRSP, "
                      "IRA...) are tracked in full but can be left out of tax reports.")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.acct_list = QLabel()
        self.acct_list.setWordWrap(True)
        lay.addWidget(self.acct_list)
        acct_row = QHBoxLayout()
        acct_row.setSpacing(8)
        self.acct_name = QLineEdit()
        self.acct_name.setPlaceholderText("Account name")
        self.acct_status = ThemedComboBox()
        self.acct_status.addItems(VALID_TAX_STATUSES)
        acct_btn = QPushButton("Add / update")
        acct_btn.setObjectName("SecondaryButton")
        acct_btn.clicked.connect(self._on_save_account)
        acct_row.addWidget(self.acct_name, 1)
        acct_row.addWidget(self.acct_status)
        acct_row.addWidget(acct_btn)
        lay.addLayout(acct_row)
        right.addWidget(acct_card)
        right.addStretch()

        mid.addLayout(right, 1)
        col.addLayout(mid)

        card, lay = self._card("Realized Gains / Losses")
        self.realized_page = RealizedPage(self.gl, self.engine, REALIZED_COMPACT, compact=True,
                                          money=lambda total: fmt_money(total, signed=True))
        lay.addWidget(self.realized_page)
        col.addWidget(card)

        col.addStretch()
        return body

    # -- crypto half -----------------------------------------------------
    def _build_crypto_body(self) -> QWidget:
        body = QWidget()
        col = QVBoxLayout(body)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(16)

        try:
            self.crypto_engine = CryptoEngine(self.gl)
        except Exception as e:
            logger.exception(f"Simple Crypto: engine unavailable: {e}")
            card, lay = self._card("Crypto unavailable")
            msg = QLabel(f"The crypto data could not be loaded.\n\n{e}")
            msg.setWordWrap(True)
            msg.setStyleSheet("color: #b00020;")
            lay.addWidget(msg)
            col.addWidget(card)
            col.addStretch()
            return body

        self.crypto_import_manager = InvestmentImportManager(self)
        self.crypto_import_manager.data_imported.connect(self._after_change)

        card, lay = self._card("Holdings")
        self.crypto_holdings_page = CryptoHoldingsPage(self.gl, self.crypto_engine, CRYPTO_HOLDINGS_COMPACT,
                                                       compact=True)
        self.crypto_holdings_page.holding_selected.connect(self._on_crypto_holding_picked)
        lay.addWidget(self.crypto_holdings_page)
        col.addWidget(card)

        # ---- mid row: price chart (left) | Actions (right) ----
        mid = QHBoxLayout()
        mid.setSpacing(16)

        chart_card, self.crypto_chart_canvas, self.crypto_chart_figure, \
            self.crypto_chart_footer = self._build_price_chart_card("Price")
        mid.addWidget(chart_card, 1)

        right = QVBoxLayout()
        right.setSpacing(16)

        actions_card, actions_lay = self._card("Actions")
        grid = QGridLayout()
        grid.setSpacing(8)
        actions = (("Buy", self._c_buy), ("Sell", self._c_sell), ("Transfer", self._c_transfer),
                   ("Reward", self._c_reward), ("Undo", self._c_undo))
        for i, (text, handler) in enumerate(actions):
            b = QPushButton(text)
            b.setObjectName("SecondaryButton")
            b.clicked.connect(handler)
            grid.addWidget(b, i // 3, i % 3)
        actions_lay.addLayout(grid)
        import_btn = QPushButton("Import CSV...")
        import_btn.setObjectName("SecondaryButton")
        import_btn.clicked.connect(self._c_import_csv)
        actions_lay.addWidget(import_btn)

        # Everything else lives behind one button; each entry slides in on a card.
        self.crypto_lots_page = CryptoLotsPage(self.gl, self.crypto_engine, compact=True)
        more_btn = QPushButton("More...")
        more_btn.setObjectName("SecondaryButton")
        more_btn.clicked.connect(self._c_more)
        self.crypto_more_button = more_btn
        actions_lay.addWidget(more_btn)
        hint = QLabel("New here? Open More... to add a wallet, then a holding in it, before recording anything.")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        actions_lay.addWidget(hint)
        right.addWidget(actions_card)
        right.addStretch()

        mid.addLayout(right, 1)
        col.addLayout(mid)

        card, lay = self._card("Realized Gains / Losses")
        self.crypto_realized_page = CryptoRealizedPage(self.gl, self.crypto_engine, CRYPTO_REALIZED_COMPACT,
                                                       compact=True, money=lambda total: fmt_money(total, signed=True))
        lay.addWidget(self.crypto_realized_page)
        col.addWidget(card)

        col.addStretch()
        return body

    # -------------------------------------------------------------- theme

    def set_dark_mode(self, is_dark: bool):
        self.is_dark_mode = bool(is_dark)
        self._theme = DARK if is_dark else LIGHT
        if hasattr(self, "acct_status"):
            self.acct_status.set_dark_theme(self.is_dark_mode)
        self.refresh()

    def set_simple_mode(self, simple: bool):
        """No-op. Present because ui_main walks _mode_aware_tabs(); this
        screen only ever exists in Simple Mode."""
        return

    def _apply_theme(self):
        t = self._theme
        extra = f"""
            QTableWidget {{ background: {t['card']}; color: {t['text']};
                            border: 1px solid {t['border']}; border-radius: 8px;
                            gridline-color: {t['border']}; }}
            QHeaderView::section {{ background: {t['card']}; color: {t['muted']};
                                    border: none; border-bottom: 1px solid {t['border']};
                                    padding: 4px; font-weight: 700; }}
            QCheckBox {{ color: {t['text']}; }}
            QFrame#CardPanel {{ background: {t['page']}; border-left: 1px solid {t['border']}; }}
            QPushButton#BackButton {{ color: {t['accent']}; border: none; background: transparent;
                                      font-size: 12px; padding: 4px 6px; text-align: left; }}
            QLabel#CardHeading {{ color: {t['text']}; font-size: 18px; font-weight: 700; }}
            QLabel#SectionHeading {{ color: {t['text']}; font-weight: 700; padding-top: 6px; }}
            QPushButton#MenuEntry {{ background: {t['card']}; color: {t['text']}; border: 1px solid {t['border']};
                                     border-radius: 10px; padding: 10px 12px; text-align: left; font-weight: 600; }}
            QPushButton#MenuEntry:hover {{ background: {t['accent_soft']}; }}
        """
        self.setStyleSheet(stylesheet(t, "InvestmentsPage") + extra)
        if getattr(self, "tax_page", None) is not None:
            self.tax_page.apply_theme(self.is_dark_mode)

    # ------------------------------------------------------------- refresh

    def _after_change(self):
        self.refresh()
        self.data_modified.emit()

    def refresh(self):
        self._apply_theme()
        self._rebind_engines_if_needed()
        if self.engine is not None:
            self._refresh_investments()
        else:
            self._render_chart()
        if self.crypto_engine is not None:
            self._refresh_crypto()
        else:
            self._render_crypto_chart()
    def _rebind_engines_if_needed(self):
        """ui_main._rebind_ledger_to_tabs reassigns self.gl after an unlock
        and then calls refresh(). The engines captured the previous ledger in
        their constructors, so rebuild them against the new one here -- and
        rebind the pages, which hold both the ledger and the engine."""
        try:
            changed = False
            if self.engine is not None and getattr(self.engine, "gl", None) is not self.gl:
                self.engine = InvestmentEngine(self.gl)
                changed = True
            if (self.crypto_engine is not None
                    and getattr(self.crypto_engine, "gl", None) is not self.gl):
                self.crypto_engine = CryptoEngine(self.gl)
                changed = True
            if not changed:
                return
            for name, engine in (
                ("holdings_page", self.engine),
                ("dist_page", self.engine),
                ("tax_page", self.engine),
                ("lots_page", self.engine),
                ("realized_page", self.engine),
                ("crypto_holdings_page", self.crypto_engine),
                ("crypto_lots_page", self.crypto_engine),
                ("crypto_realized_page", self.crypto_engine),
            ):
                page = getattr(self, name, None)
                bind = getattr(page, "bind", None)
                if page is not None and callable(bind):
                    bind(self.gl, engine)
        except Exception:
            logger.exception("Simple Investments: could not rebind engines to the new ledger")

    def _positions(self) -> List[tuple]:
        if self.engine is None:
            return []
        return [(h.symbol, h.investment_account) for h in self.engine.list_holdings()]

    def _cash_names(self) -> List[str]:
        return sorted(name for name, acc in self.gl.accounts.items()
                      if acc.account_type == "Asset")

    def _refresh_investments(self):
        accounts = self.engine.list_investment_accounts()
        self.acct_list.setText(
            "Accounts: " + (", ".join(f"{a.name} ({a.tax_status})" for a in accounts)
                            if accounts else "none yet"))
        for page in (self.holdings_page, self.lots_page, self.realized_page, self.dist_page, self.tax_page):
            page.bind(self.gl, self.engine)
        self.holdings_page.refresh()
        self._chart_symbol = self.holdings_page.restore_selection(self._chart_symbol)
        selected = self.holdings_page.selected_position()
        self.lots_page.show_position(*selected) if selected else self.lots_page.show_position(None)
        self.realized_page.refresh()
        self.dist_page.refresh()
        self.tax_page.refresh()
        self._render_chart()

    def _refresh_crypto(self):
        pages = (self.crypto_holdings_page, self.crypto_lots_page, self.crypto_realized_page)
        for page in pages:
            page.bind(self.gl, self.crypto_engine)
        selected = self.crypto_holdings_page.selected_position()
        self.crypto_holdings_page.refresh()
        if selected:
            self._crypto_chart_symbol = self.crypto_holdings_page.restore_selection(*selected)
        else:
            self._crypto_chart_symbol = self.crypto_holdings_page.restore_selection(self._crypto_chart_symbol)
        selected = self.crypto_holdings_page.selected_position()
        self.crypto_lots_page.show_position(*selected) if selected else self.crypto_lots_page.show_position(None)
        self.crypto_realized_page.refresh()
        self._render_crypto_chart()

    # -------------------------------------------------------------- charts

    def _chart_theme(self) -> dict:
        t = self._theme
        return {"fig_bg": t["card"], "ax_bg": t["card"], "text": t["text"],
                "grid": t["border"], "tick": t["muted"],
                "legend_bg": t["card"], "legend_text": t["text"]}

    def _windowed_series(self, symbol: str):
        """Read price history once, window it, and collapse duplicate dates.

        Prices are stored per symbol (shared across positions), so two holdings
        in one symbol chart the same series."""
        today = _date.today()
        cutoff = (today - timedelta(days=PRICE_WINDOW_DAYS)).isoformat()
        rows = price_history.get_price_history(self.gl, symbol)
        by_date = {}
        currency = None
        for row in rows:
            if currency is None and row.get("currency"):
                currency = row["currency"]
            d = row["date"]
            if d < cutoff:
                continue
            by_date[d] = row["price"]          # date-ordered; keep the last per date
        series = [(d, by_date[d]) for d in sorted(by_date)]
        return series, currency

    def _draw_chart(self, figure, canvas, footer, symbol: Optional[str], empty_text: str):
        """Shared draw routine for both halves. Mirrors the theming sequence in
        simple_reports_tab.py:607-646."""
        theme = self._chart_theme()
        figure.clear()
        figure.set_facecolor(theme["fig_bg"])
        ax = figure.add_subplot(111)
        ax.set_facecolor(theme["ax_bg"])
        try:
            if not symbol:
                price_history_line(ax, [], "—", theme=theme)
                footer.setText(empty_text)
            else:
                series, currency = self._windowed_series(symbol)
                subtitle = "1 year" + (f" · {currency}" if currency else "")
                price_history_line(ax, series, symbol, subtitle=subtitle, theme=theme)
                if series:
                    footer.setText(
                        f"{len(series)} price point(s) on file for {symbol} over the "
                        "last year. Prices are recorded when you refresh prices or "
                        "import a price CSV.")
                else:
                    footer.setText(
                        f"No price history for {symbol} yet. Use Refresh Prices, "
                        "or import a price CSV.")
        except Exception as exc:
            ax.clear()
            ax.text(0.5, 0.5, f"Could not draw chart:\n{exc}",
                    ha="center", va="center", transform=ax.transAxes, color="red")
        canvas.draw()

    def _render_chart(self):
        if not hasattr(self, "chart_figure"):
            return
        self._draw_chart(self.chart_figure, self.chart_canvas, self.chart_footer,
                         self._chart_symbol, "No holdings yet.")

    def _render_crypto_chart(self):
        if not hasattr(self, "crypto_chart_figure"):
            return
        self._draw_chart(self.crypto_chart_figure, self.crypto_chart_canvas,
                         self.crypto_chart_footer, self._crypto_chart_symbol,
                         "No crypto holdings yet.")

    def _on_holding_picked(self, symbol: str):
        self._chart_symbol = symbol
        self._render_chart()

    def _show_window(self, window):
        window.show()
        window.raise_()
        window.activateWindow()

    def _on_crypto_holding_picked(self, asset: str):
        self._crypto_chart_symbol = asset
        self._render_crypto_chart()

    # ------------------------------------------------------------- actions

    def _make_card(self, form_class, with_cash: bool = True, ok_text=None, actions=None) -> ActionFormCard:
        """A shared form on a card, starting on the holding picked in the table."""
        positions, show = self._positions_and_show()
        form = _themed_form(form_class, self.engine, positions, show, self._cash_names() if with_cash else ())
        selected = self.holdings_page.selected_position()
        if selected:
            form.preselect(*selected)
        card_actions = actions(form) if actions else None
        card = ActionFormCard(form, message_filter=ledger_messages.for_simple_mode, ok_text=ok_text,
                              actions=card_actions)
        card.apply_theme(self.is_dark_mode)
        return card

    def _show_card(self, card: ActionFormCard, on_success=None):
        """Slide a form card in. Success closes the cards, refreshes and says what
        was recorded; Cancel goes back one card."""
        def succeeded(message: str):
            self.cards.clear()
            self._after_change()
            if on_success is not None:
                on_success(message)
            elif message:
                QMessageBox.information(self, "Recorded", message)
        card.succeeded.connect(succeeded)
        card.cancelled.connect(self.cards.pop)
        self.cards.push(card, card.title, disposable=True)

    def _positions_and_show(self):
        show = len(self.engine.list_investment_accounts()) > 1
        return self._positions(), show

    def _on_buy(self):
        self._show_card(self._make_card(BuyForm))

    def _on_sell(self):
        self._show_card(self._make_card(SellForm))

    def _on_dividend(self):
        self._show_card(self._make_card(IncomeForm))

    def _on_drip(self):
        self._show_card(self._make_card(DripForm, with_cash=False))

    def _on_split(self):
        self._show_card(self._make_card(SplitForm, with_cash=False))

    def _on_undo(self):
        self._show_card(self._make_card(UndoForm, with_cash=False))

    # ---------------------------------------------------------- the More card

    def _on_more(self):
        """One card listing what isn't on the main surface."""
        self._push_menu((
            ("Add holding", "Start tracking a security or fund.", self._on_add_holding),
            ("Holding settings", "How a holding's sales are matched to cost, and the currency of its price.",
             self._on_holding_settings),
            ("Open lots", "The lots of the holding selected in the table.", self._on_open_lots),
            ("Income history", "Dividends, interest and other income.", self._on_income_history),
            ("Tax review", "Superficial losses, and purchases by a spouse or a corporation you control.",
             self._on_tax_review),
        ))

    def _push_menu(self, entries):
        """A More card: each entry is (caption, description, handler)."""
        menu = QWidget()
        lay = QVBoxLayout(menu)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        menu.entry_buttons = {}
        for caption, description, handler in entries:
            button = QPushButton(caption)
            button.setObjectName("MenuEntry")
            button.clicked.connect(lambda _checked=False, h=handler: h())
            note = QLabel(description)
            note.setObjectName("Muted")
            note.setWordWrap(True)
            note.setContentsMargins(4, 0, 4, 0)
            entry = QVBoxLayout()                         # a button and its note belong together
            entry.setSpacing(3)
            entry.addWidget(button)
            entry.addWidget(note)
            lay.addLayout(entry)
            menu.entry_buttons[caption] = button
        lay.addStretch(1)
        self.cards.push(menu, "More", disposable=True)

    def _on_add_holding(self):
        self._show_card(self._make_card(AddHoldingForm, with_cash=False))

    def _on_holding_settings(self):
        def actions(form):
            return [("Change method...", form.submit_method), ("Set price currency", form.submit_currency)]
        self._show_card(self._make_card(HoldingSettingsForm, with_cash=False, actions=actions),
                        on_success=lambda message: QMessageBox.information(self, "Saved", message))

    def _on_open_lots(self):
        selected = self.holdings_page.selected_position()
        self.lots_page.show_position(*selected) if selected else self.lots_page.show_position(None)
        self.cards.push(self.lots_page, "Open lots")

    def _on_income_history(self):
        self.dist_page.refresh()
        self.cards.push(self.dist_page, "Income history")

    def _on_tax_review(self):
        self.tax_page.refresh()
        self.cards.push(self.tax_page, "Tax review")

    def _on_save_account(self):
        result = run_with_confirmation(
            lambda confirmed: save_brokerage_account(self.engine, self.acct_name.text(),
                                                     self.acct_status.currentText(), confirmed),
            lambda title, text: QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes)
        if result.outcome == INVALID:
            QMessageBox.warning(self, "Invalid input", result.message)
        elif result.outcome == NO_CHANGE:
            QMessageBox.information(self, "No change", result.message)
        elif result.outcome == CANCELLED:
            return
        elif result.ok:
            self.acct_name.clear()
            self._after_change()
        else:
            QMessageBox.warning(self, "Failed", ledger_messages.for_simple_mode(result.message))

    # -- crypto actions --------------------------------------------------
    def _c_positions(self) -> List[tuple]:
        wallets = {w.id: w.name for w in self.crypto_engine.list_wallets()}
        return [(h.asset, wallets.get(h.wallet_id, "?")) for h in self.crypto_engine.list_holdings()]

    def _make_crypto_card(self, form_class, with_cash: bool = True, ok_text=None) -> ActionFormCard:
        """A shared crypto form on a card, starting on the holding picked in the table."""
        show = len(self.crypto_engine.list_wallets()) > 1
        form = _themed_form(form_class, self.crypto_engine, self._c_positions(), show,
                            self._cash_names() if with_cash else ())
        selected = self.crypto_holdings_page.selected_position()
        if selected:
            form.preselect(*selected)
        card = ActionFormCard(form, message_filter=ledger_messages.for_simple_mode, ok_text=ok_text)
        card.apply_theme(self.is_dark_mode)
        return card

    def _c_buy(self):
        self._show_card(self._make_crypto_card(CryptoBuyForm))

    def _c_sell(self):
        self._show_card(self._make_crypto_card(CryptoSellForm))

    def _c_transfer(self):
        self._show_card(self._make_crypto_card(CryptoTransferForm, with_cash=False))

    def _c_reward(self):
        self._show_card(self._make_crypto_card(CryptoRewardForm, with_cash=False))

    def _c_undo(self):
        self._show_card(self._make_crypto_card(CryptoUndoForm, with_cash=False))

    def _c_add_wallet(self):
        self._show_card(self._make_crypto_card(CryptoAddWalletForm, with_cash=False))

    def _c_add_holding(self):
        self._show_card(self._make_crypto_card(CryptoAddHoldingForm, with_cash=False))

    def _c_more(self):
        """The crypto half's More card: what isn't on the main surface."""
        self._push_menu((
            ("Add wallet", "Add a wallet you control or an exchange account.", self._c_add_wallet),
            ("Add holding", "Start tracking an asset in one of your wallets.", self._c_add_holding),
            ("Open lots", "The lots of the holding selected in the table.", self._c_open_lots),
        ))

    def _c_open_lots(self):
        selected = self.crypto_holdings_page.selected_position()
        self.crypto_lots_page.show_position(*selected) if selected else self.crypto_lots_page.show_position(None)
        self.cards.push(self.crypto_lots_page, "Open lots")

    # ---------------------------------------------------------- CSV import

    def _on_import_csv(self):
        if self.engine is None:
            return
        card = self._make_card(ImportSettingsForm, ok_text="Import CSV...")

        def settled(_message: str):
            brokerage, cash, report_line, method, dividend_type = card.form.settings()
            self.import_manager.start_csv_import(
                self._investment_poster(brokerage, cash, report_line, method, dividend_type),
                dialog_caption="Import Investment Transactions CSV")
        self._show_card(card, on_success=settled)

    def _investment_poster(self, brokerage, cash, report_line, method, dividend_type):
        return build_investment_poster(
            self.engine, brokerage=brokerage, cash_account=cash, report_line=report_line, method=method,
            dividend_type=dividend_type, messages=_INVESTMENT_POSTER_MESSAGES)

    def _c_import_csv(self):
        if self.crypto_engine is None:
            return
        card = self._make_crypto_card(CryptoImportSettingsForm, ok_text="Import CSV...")

        def settled(_message: str):
            wallet, cash, report_line, method = card.form.settings()
            self.crypto_import_manager.start_csv_import(
                self._crypto_poster(wallet, cash, report_line, method),
                dialog_caption="Import Crypto Transactions CSV")
        self._show_card(card, on_success=settled)

    def _crypto_poster(self, wallet, cash, report_line, method):
        return build_crypto_poster(
            self.crypto_engine, wallet=wallet, cash_account=cash, report_line=report_line, method=method,
            messages=_CRYPTO_POSTER_MESSAGES)

    # --------------------------------------------------------- price hooks

    def held_symbols(self) -> List[str]:
        if self.engine is None:
            return []
        return sorted({h.symbol for h in self.engine.list_holdings()})

    def held_assets(self) -> List[str]:
        if self.crypto_engine is None:
            return []
        return sorted({h.asset for h in self.crypto_engine.list_holdings()})
