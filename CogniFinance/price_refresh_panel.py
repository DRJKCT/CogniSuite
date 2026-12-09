# price_refresh_panel.py
# For CogniFinance -- the opt-in "Live Price Lookup" panel and its network call
# log viewer, shared by the Pro and Simple Investments screens.
#
# Moved out of investments_tab.py (unchanged) so the Simple screen no longer
# has to import the whole Pro module just to show this panel. investments_tab
# still re-exports both names, so existing imports keep working.

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGroupBox, QLabel, QPushButton, QCheckBox, QTableWidget,
    QTableWidgetItem, QHeaderView, QMessageBox, QDialog, QDialogButtonBox, QAbstractItemView,
)

import network_call_log
import price_fetch


class NetworkCallLogDialog(QDialog):
    """Read-only view of network_call_log.py's recent entries -- the
    trust artifact: 'I clicked Refresh, here's exactly what that
    triggered.'"""

    def __init__(self, gl, parent=None):
        super().__init__(parent)
        self.gl = gl
        self.setWindowTitle("Network Call Log — Price Refresh")
        self.resize(640, 360)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            "Every price-fetch call this app has made, most recent first. "
            "No account data, balances, or identifiers are ever logged here."
        ))
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Time (UTC)", "Source", "Symbols", "Outcome", "Detail"])
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
        self._reload()

    def _reload(self):
        rows = network_call_log.get_recent(self.gl, limit=200)
        self.table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            for c, key in enumerate(("timestamp", "source", "symbols", "outcome", "detail")):
                item = QTableWidgetItem(str(row.get(key, "")))
                if key == "outcome" and row.get(key) == "failure":
                    item.setForeground(Qt.GlobalColor.red)
                self.table.setItem(r, c, item)


class PriceRefreshPanel(QWidget):
    """The opt-in, manual-trigger-only price refresh control. Firm
    rules enforced here: unchecked (disabled) on first load every time
    unless the user has explicitly enabled it before (state persists
    via price_fetch.py's own settings table, not a UI-only toggle);
    the refresh buttons only ever fire from a direct click; nothing in
    this class runs on a timer or on tab-show."""

    prices_updated = pyqtSignal()

    def __init__(self, gl, get_stock_symbols, get_crypto_symbols, parent=None):
        super().__init__(parent)
        self.gl = gl
        self._get_stock_symbols = get_stock_symbols
        self._get_crypto_symbols = get_crypto_symbols

        box = QGroupBox("Live Price Lookup (optional, network required)")
        layout = QVBoxLayout(box)

        self.enable_checkbox = QCheckBox("Enable price lookups")
        self.enable_checkbox.setChecked(price_fetch.is_enabled(self.gl))
        self.enable_checkbox.toggled.connect(self._on_toggle_enabled)
        layout.addWidget(self.enable_checkbox)

        disclosure = QLabel(price_fetch.DISCLOSURE_TEXT)
        disclosure.setWordWrap(True)
        disclosure.setStyleSheet("color: #555; font-size: 11px;")
        layout.addWidget(disclosure)

        btn_row = QHBoxLayout()
        self.refresh_stocks_btn = QPushButton("Refresh Stock Prices")
        self.refresh_stocks_btn.clicked.connect(lambda: self._do_refresh("stock"))
        self.refresh_crypto_btn = QPushButton("Refresh Crypto Prices")
        self.refresh_crypto_btn.clicked.connect(lambda: self._do_refresh("crypto"))
        self.view_log_btn = QPushButton("View Network Call Log")
        self.view_log_btn.clicked.connect(self._show_log)
        btn_row.addWidget(self.refresh_stocks_btn)
        btn_row.addWidget(self.refresh_crypto_btn)
        btn_row.addWidget(self.view_log_btn)
        layout.addLayout(btn_row)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(box)

        self._update_button_states()

    def _on_toggle_enabled(self, checked: bool):
        price_fetch.set_enabled(self.gl, checked)
        self._update_button_states()

    def _update_button_states(self):
        enabled = self.enable_checkbox.isChecked()
        self.refresh_stocks_btn.setEnabled(enabled)
        self.refresh_crypto_btn.setEnabled(enabled)

    def _do_refresh(self, asset_kind: str):
        symbols = self._get_stock_symbols() if asset_kind == "stock" else self._get_crypto_symbols()
        if not symbols:
            QMessageBox.information(self, "Nothing to refresh", "No holdings of this kind yet.")
            return
        try:
            results = price_fetch.refresh_prices(self.gl, symbols, asset_kind)
        except price_fetch.PriceFetchDisabledError as e:
            QMessageBox.warning(self, "Disabled", str(e))
            return
        succeeded = [s for s, err in results.items() if err is None]
        failed = {s: err for s, err in results.items() if err is not None}
        msg = f"Updated: {', '.join(succeeded) if succeeded else 'none'}."
        if failed:
            msg += "\n\nFailed:\n" + "\n".join(f"  {s}: {err}" for s, err in failed.items())
        QMessageBox.information(self, "Price Refresh", msg)
        self.prices_updated.emit()

    def _show_log(self):
        NetworkCallLogDialog(self.gl, self).exec()
