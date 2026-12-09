"""
settings_tab.py ver 1.5
For CogniFinance ver 0.9.73
Encapsulates the Settings & Preferences tab UI.

v1.1: the Currency control is the ledger's BASE currency (stored in the
ledger DB, not ui_config.json). It can be changed only until the first
transaction is recorded; after that it is shown read-only.
v1.2: Added ThemedComboBox to fix native popup frame artifacts (black
borders above/below dropdown) in light theme.
v1.3: Rewrote ThemedComboBox using QProxyStyle to intercept frame drawing
at the style level.
v1.4: Replaced with palette-based fix on popup window.
v1.5: Improved popup fix using showPopup() override with QTimer.singleShot
to reliably catch popup window creation.
v1.6: ThemedComboBox moved to themed_combo.py (still importable from here).
"""
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QLabel, QGroupBox, QFormLayout,
    QComboBox, QCheckBox, QPushButton, QHBoxLayout, QMessageBox,
    QScrollArea, QFrame, QListView
)
from PyQt6.QtCore import pyqtSignal, Qt, QTimer
from PyQt6.QtGui import QFont


from themed_combo import ThemedComboBox  # moved to its own module; re-exported here


from price_fetch_settings import PriceFetchSettingsGroup
import ui_config
import simple_mode

# (ISO code, symbol). The ledger accepts any 3-letter code; this is the
# list offered in the UI. A base currency already in the ledger that isn't
# listed here is added to the combo automatically.
BASE_CURRENCY_CHOICES = [
    ("USD", "$"), ("CAD", "$"), ("EUR", "\u20ac"), ("GBP", "\u00a3"),
    ("AUD", "$"), ("NZD", "$"), ("CHF", "CHF"), ("JPY", "\u00a5"),
    ("MXN", "$"), ("INR", "\u20b9"),
]


class SettingsTab(QWidget):
    """Settings and preferences tab."""
    theme_changed = pyqtSignal(str)
    theme_preview = pyqtSignal(str)  # Live preview while the user is still choosing
    simple_mode_changed = pyqtSignal(bool)
    base_currency_changed = pyqtSignal(str)  # ISO code, after the ledger accepted it
    settings_changed = pyqtSignal()  # Emitted when any setting is saved
    tutorials_requested = pyqtSignal()  # The user asked for the Pro tutorials
    onboarding_test_requested = pyqtSignal()  # Temporary: replay first-run onboarding

    def __init__(self, parent=None, gl=None):
        super().__init__(parent)
        self.gl = gl
        self.is_simple_mode = simple_mode.load_simple_mode()
        self._init_ui()

    def _init_ui(self):
        # Content lives in a scroll area so this tab never forces the whole
        # window to be taller than the screen (matters at 125%+ display scaling).
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; }")
        content = QWidget()
        content.setObjectName("settingsContent")
        content.setStyleSheet("#settingsContent { background: transparent; }")
        scroll.setWidget(content)
        outer.addWidget(scroll)

        layout = QVBoxLayout(content)

        # Header
        title = QLabel("Settings & Preferences")
        title.setFont(QFont("Inter", 16, QFont.Weight.Bold))
        title.setStyleSheet("color: #10B981; margin-bottom: 10px;")
        layout.addWidget(title)

        # General Settings Group
        general_group = QGroupBox("General Settings")
        general_layout = QFormLayout(general_group)

        self.theme_combo = ThemedComboBox()
        self.theme_combo.addItems(["Light Mode", "Dark Mode", "System Default"])
        self.theme_combo.setCurrentText("Light Mode")
        # Preview, don't commit: the theme applies as the user browses and is
        # only persisted by _save_settings(). Connected after the initial text
        # so constructing the tab does not emit a preview.
        self.theme_combo.currentIndexChanged.connect(self._emit_theme_preview)
        general_layout.addRow("Theme:", self.theme_combo)

        self.date_format_combo = ThemedComboBox()
        self.date_format_combo.addItems(["YYYY-MM-DD", "MM/DD/YYYY", "DD/MM/YYYY"])
        self.date_format_combo.setCurrentText("YYYY-MM-DD")
        general_layout.addRow("Date Format:", self.date_format_combo)

        # Base (reporting) currency. The ledger is the source of truth, so
        # this is NOT saved to ui_config.json -- see _persisted_widgets().
        self.currency_combo = ThemedComboBox()
        for code, symbol in BASE_CURRENCY_CHOICES:
            self.currency_combo.addItem(self._currency_label(code, symbol), code)
        general_layout.addRow("Base currency:", self.currency_combo)

        self.currency_help = QLabel("")
        self.currency_help.setWordWrap(True)
        self.currency_help.setStyleSheet("color: #6B7280; font-size: 11px;")
        general_layout.addRow(self.currency_help)

        layout.addWidget(general_group)

        # Security Settings Group
        security_group = QGroupBox("Security")
        security_layout = QFormLayout(security_group)

        self.auto_lock_check = QCheckBox("Auto-lock after inactivity")
        self.auto_lock_check.setChecked(True)
        security_layout.addRow(self.auto_lock_check)

        self.lock_timeout_combo = ThemedComboBox()
        self.lock_timeout_combo.addItems(["5 minutes", "10 minutes", "15 minutes", "30 minutes"])
        self.lock_timeout_combo.setCurrentText("10 minutes")
        security_layout.addRow("Lock Timeout:", self.lock_timeout_combo)

        self.auto_lock_passphrase_check = QCheckBox(
            "Require passphrase after auto-lock (ignore saved keyring)")
        self.auto_lock_passphrase_check.setChecked(True)
        self.auto_lock_passphrase_check.setToolTip(
            "On: an auto-lock can only be cleared with your passphrase, and a "
            "relaunch while locked asks for it too. Off: the OS keyring may "
            "open the app, as it already does on a normal launch.")
        security_layout.addRow(self.auto_lock_passphrase_check)

        layout.addWidget(security_group)

        # Import/Export Settings
        import_group = QGroupBox("Import & Export")
        import_layout = QFormLayout(import_group)

        self.auto_categorize_check = QCheckBox("Auto-categorize transactions using rules")
        self.auto_categorize_check.setChecked(True)
        import_layout.addRow(self.auto_categorize_check)

        self.default_import_account = ThemedComboBox()
        self.default_import_account.addItems(["Auto-detect", "Checking Account", "Credit Card"])
        import_layout.addRow("Default Import Account:", self.default_import_account)

        layout.addWidget(import_group)

        # Backup Settings
        backup_group = QGroupBox("Backup Settings")
        backup_layout = QFormLayout(backup_group)

        self.backup_location_btn = QPushButton("Change Backup Location...")
        backup_layout.addRow(self.backup_location_btn)

        layout.addWidget(backup_group)

        # --- Simple Mode ---
        mode_group = QGroupBox("Simple Mode")
        mode_layout = QVBoxLayout(mode_group)

        self.simple_mode_check = QCheckBox("Show the simplified view of CogniFinance")
        self.simple_mode_check.setChecked(self.is_simple_mode)
        self.simple_mode_check.toggled.connect(self._on_simple_mode_toggled)
        mode_layout.addWidget(self.simple_mode_check)

        mode_help = QLabel(
            "Simple Mode collapses some screens into a plainer view. It "
            "changes what you see, never what is recorded: your "
            "transactions, patterns, budgets, reconciliations and audit "
            "trail are identical in either mode, and switching back and "
            "forth never asks you to redo anything."
        )
        mode_help.setWordWrap(True)
        mode_layout.addWidget(mode_help)

        self.simple_mode_status = QLabel("")
        self.simple_mode_status.setWordWrap(True)
        self.simple_mode_status.setStyleSheet("color: #6B7280; font-size: 11px;")
        mode_layout.addWidget(self.simple_mode_status)

        # Reversibility: the reconciliation tab can be hidden in Simple
        # Mode, but must stay reachable through this toggle.
        self.show_reconcile_check = QCheckBox("Show Reconciliation tab")
        self.show_reconcile_check.setChecked(True)
        self.show_reconcile_check.toggled.connect(
            lambda checked: None  # BudgetApp reads state directly
        )
        mode_layout.addWidget(self.show_reconcile_check)

        layout.addWidget(mode_group)
        self._refresh_simple_mode_status()

        # --- Tutorials ------------------------------------------------------
        tutorials_group = QGroupBox("Tutorials")
        tutorials_layout = QVBoxLayout(tutorials_group)
        tutorials_help = QLabel(
            "Short, hands-on tours of each Pro tab, one at a time, on practice "
            "data. The tutorial list keeps your place between visits."
        )
        tutorials_help.setWordWrap(True)
        tutorials_layout.addWidget(tutorials_help)
        self.tutorials_button = QPushButton("Open Pro tutorials")
        self.tutorials_button.setObjectName("SecondaryButton")
        self.tutorials_button.clicked.connect(lambda: self.tutorials_requested.emit())
        tutorials_layout.addWidget(self.tutorials_button)

        # Temporary test control: exercise the first-run Simple/Pro screen
        # without resetting the profile. Remove this block when done.
        self.onboarding_test_button = QPushButton(
            "Test first-run onboarding (temporary)")
        self.onboarding_test_button.setObjectName("SecondaryButton")
        self.onboarding_test_button.setToolTip(
            "Opens the first-run Simple/Pro choice screen again. "
            "Temporary test control.")
        self.onboarding_test_button.clicked.connect(
            lambda: self.onboarding_test_requested.emit())
        tutorials_layout.addWidget(self.onboarding_test_button)
        layout.addWidget(tutorials_group)

        # Online price refresh (opt-in; stored in the ledger DB, applies immediately)
        if self.gl is not None:
            self.price_fetch_group = PriceFetchSettingsGroup(self.gl)
            layout.addWidget(self.price_fetch_group)

        # Save button
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        save_btn = QPushButton("Save Settings")

        save_btn.clicked.connect(self._save_settings)
        btn_layout.addWidget(save_btn)
        layout.addLayout(btn_layout)

        layout.addStretch()
        self._load_settings()
        self.refresh_currency()

    # ------------------------------------------------------------------
    # Persistence (ui_config.json -> "settings"). The theme is NOT stored
    # here: it already travels through theme_changed -> ui_main, which saves
    # and restores it itself.
    # ------------------------------------------------------------------
    _SECTION = "settings"

    def _persisted_widgets(self):
        # The base currency lives in the ledger, not here.
        return {
            "date_format": self.date_format_combo,
            "auto_lock": self.auto_lock_check,
            "lock_timeout": self.lock_timeout_combo,
            ui_config.AUTO_LOCK_PASSPHRASE_KEY: self.auto_lock_passphrase_check,
            "auto_categorize": self.auto_categorize_check,
            "default_import_account": self.default_import_account,
        }

    def _load_settings(self):
        """Apply saved values. Unknown/invalid values are ignored so a stale
        or hand-edited file can never put a control into an impossible state."""
        saved = ui_config.load_section(self._SECTION)
        for key, widget in self._persisted_widgets().items():
            if key not in saved:
                continue
            value = saved[key]
            if isinstance(widget, QCheckBox):
                if isinstance(value, bool):
                    widget.setChecked(value)
            elif isinstance(widget, QComboBox):
                if isinstance(value, str) and widget.findText(value) >= 0:
                    widget.setCurrentText(value)

    def _collect_settings(self) -> dict:
        values = {}
        for key, widget in self._persisted_widgets().items():
            if isinstance(widget, QCheckBox):
                values[key] = widget.isChecked()
            else:
                values[key] = widget.currentText()
        return values

    def _emit_theme_preview(self, _index: int = 0):
        """Emit the theme the user is browsing, without persisting it."""
        self.theme_preview.emit(
            ui_config.theme_mode_from_combo_text(self.theme_combo.currentText()))

    def refresh(self):
        """Re-read the shared "settings" section and the ledger currency.

        Both Settings screens write the same section, and both are built once
        at startup. Showing this screen must therefore re-read the file, or a
        value saved in the other mode would be shown stale here and written
        back over it on the next Save.
        """
        self._load_settings()
        self.refresh_currency()

    def _save_settings(self):
        """Save settings and emit theme change signal."""
        if not self._apply_base_currency():
            return
        try:
            ui_config.update_section(self._SECTION, self._collect_settings())
        except Exception as e:
            QMessageBox.warning(self, "Settings Not Saved",
                f"Your settings could not be saved:\n{e}")
            return

        theme_text = self.theme_combo.currentText()

        if "Dark" in theme_text:
            self.theme_changed.emit("dark")
        elif "System" in theme_text:
            self.theme_changed.emit("system")
        else:
            self.theme_changed.emit("light")

        self.settings_changed.emit()

        QMessageBox.information(self, "Settings Saved",
            "Settings have been saved successfully.\n\n"
            "Note: Some settings may require restarting the application.")

    # ------------------------------------------------------------------
    # Base currency (ledger-backed)
    # ------------------------------------------------------------------

    @staticmethod
    def _currency_label(code: str, symbol: str = "") -> str:
        return f"{code} ({symbol})" if symbol else code

    def _selected_currency_code(self) -> str:
        code = self.currency_combo.currentData()
        return code if isinstance(code, str) else self.currency_combo.currentText()[:3].upper()

    def _ledger_has_transactions(self) -> bool:
        return self.gl is not None and bool(getattr(self.gl, "transactions", None))

    def refresh_currency(self):
        """Re-read the base currency from the ledger and set the lock state.
        Safe to call any time (BudgetApp can call it after imports/posting)."""
        if self.gl is None:
            self.currency_combo.setEnabled(False)
            self.currency_help.setText("Open a ledger to set the base currency.")
            return
        code = self.gl.get_base_currency()
        idx = self.currency_combo.findData(code)
        if idx < 0:
            self.currency_combo.addItem(self._currency_label(code), code)
            idx = self.currency_combo.findData(code)
        self.currency_combo.blockSignals(True)
        self.currency_combo.setCurrentIndex(idx)
        self.currency_combo.blockSignals(False)

        locked = self._ledger_has_transactions()
        self.currency_combo.setEnabled(not locked)
        if locked:
            self.currency_help.setText(
                f"Your books are kept in {code}. The base currency is fixed once "
                "the first transaction is recorded, because every recorded amount "
                "is stored in it."
            )
            self.currency_combo.setToolTip("Can't be changed after transactions exist.")
        else:
            self.currency_help.setText(
                "All reports and balances are shown in this currency. You can "
                "change it until you record your first transaction."
            )
            self.currency_combo.setToolTip("")

    def _apply_base_currency(self) -> bool:
        """Push the chosen base currency into the ledger. Returns False if
        the save should stop (user cancelled, or the ledger refused)."""
        if self.gl is None or not self.currency_combo.isEnabled():
            return True
        code = self._selected_currency_code()
        if code == self.gl.get_base_currency():
            return True

        answer = QMessageBox.question(
            self, "Change Base Currency",
            f"Set your base currency to {code}?\n\n"
            "You can change this only until you record your first transaction. "
            "After that it is permanent for this ledger.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            self.refresh_currency()
            return False

        ok, msg = self.gl.set_base_currency(code)
        if not ok:
            QMessageBox.warning(self, "Base Currency Not Changed", msg)
            self.refresh_currency()
            return False
        self.refresh_currency()
        self.base_currency_changed.emit(code)
        return True

    def showEvent(self, event):
        # Transactions may have been recorded since the tab was built.
        self.refresh_currency()
        super().showEvent(event)

    # ------------------------------------------------------------------
    # Simple Mode
    # ------------------------------------------------------------------

    def _on_simple_mode_toggled(self, checked: bool):
        self.is_simple_mode = bool(checked)
        self._refresh_simple_mode_status()
        self.simple_mode_changed.emit(bool(checked))

    def set_simple_mode(self, simple: bool):
        simple = bool(simple)
        if simple == self.is_simple_mode:
            return
        self.is_simple_mode = simple
        self.simple_mode_check.blockSignals(True)
        self.simple_mode_check.setChecked(simple)
        self.simple_mode_check.blockSignals(False)
        self._refresh_simple_mode_status()

    def _refresh_simple_mode_status(self):
        self.simple_mode_status.setText(simple_mode.describe_unsimplified())


# ======================================================================
# Module-level helpers for reuse by SimpleSettingsTab
# ======================================================================

_SETTINGS_PERSISTED_KEYS = [
    "date_format", "auto_lock", "lock_timeout",
    ui_config.AUTO_LOCK_PASSPHRASE_KEY,
    "auto_categorize", "default_import_account"
]

def load_settings_section(gl, ui_config_section, widgets, currency_combo, currency_help):
    """Load settings from config into widgets."""
    from ui_config import load_section
    saved = load_section(ui_config_section)
    for key in _SETTINGS_PERSISTED_KEYS:
        if key not in saved:
            continue
        value = saved[key]
        widget = widgets.get(key)
        if widget is None:
            continue
        if isinstance(widget, QCheckBox):
            if isinstance(value, bool):
                widget.setChecked(value)
        elif isinstance(widget, QComboBox):
            if isinstance(value, str) and widget.findText(value) >= 0:
                widget.setCurrentText(value)
    # Refresh currency state
    if gl is not None:
        code = gl.get_base_currency()
        idx = currency_combo.findData(code)
        if idx < 0:
            currency_combo.addItem(_currency_label(code), code)
            idx = currency_combo.findData(code)
        currency_combo.blockSignals(True)
        currency_combo.setCurrentIndex(idx)
        currency_combo.blockSignals(False)
        locked = gl is not None and bool(getattr(gl, "transactions", None))
        currency_combo.setEnabled(not locked)
        if locked:
            currency_help.setText(
                f"Your books are kept in {code}. The base currency is fixed once "
                "the first transaction is recorded, because every recorded amount "
                "is stored in it."
            )
            currency_combo.setToolTip("Can't be changed after transactions exist.")
        else:
            currency_help.setText(
                "All reports and balances are shown in this currency. You can "
                "change it until you record your first transaction."
            )
            currency_combo.setToolTip("")


def collect_settings_section(widgets):
    """Collect settings from widgets into a dict."""
    values = {}
    for key in _SETTINGS_PERSISTED_KEYS:
        widget = widgets.get(key)
        if widget is None:
            continue
        if isinstance(widget, QCheckBox):
            values[key] = widget.isChecked()
        else:
            values[key] = widget.currentText()
    return values


def save_settings_section(ui_config_section, values):
    """Save settings to config."""
    from ui_config import update_section
    update_section(ui_config_section, values)


def apply_base_currency(gl, currency_combo, currency_help):
    """Apply selected base currency to ledger. Returns (success: bool, message: str)."""
    if gl is None or not currency_combo.isEnabled():
        return True, ""
    code = currency_combo.currentData()
    if code is None or not isinstance(code, str):
        code = currency_combo.currentText()[:3].upper()
    if code == gl.get_base_currency():
        return True, ""
    ok, msg = gl.set_base_currency(code)
    if ok:
        # Refresh currency state after change
        code = gl.get_base_currency()
        idx = currency_combo.findData(code)
        if idx >= 0:
            currency_combo.blockSignals(True)
            currency_combo.setCurrentIndex(idx)
            currency_combo.blockSignals(False)
        locked = bool(getattr(gl, "transactions", None))
        currency_combo.setEnabled(not locked)
    return ok, msg


def _currency_label(code: str, symbol: str = "") -> str:
    return f"{code} ({symbol})" if symbol else code
