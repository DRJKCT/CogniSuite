"""
simple_settings_tab.py ver 0.1
For CogniFinance ver 0.9.73

Simple Mode's Settings screen. Card-based responsive grid layout.
Delegates to SettingsTab logic for persistence and base currency handling.
"""
import logging
from typing import Dict, Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QWidget, QFrame, QVBoxLayout, QHBoxLayout, QLabel,
    QCheckBox, QPushButton, QScrollArea, QSizePolicy,
)

from ledger import GeneralLedger
from settings_tab import (
    SettingsTab, BASE_CURRENCY_CHOICES, ThemedComboBox,
    _SETTINGS_PERSISTED_KEYS,
    load_settings_section, collect_settings_section, save_settings_section,
    apply_base_currency, _currency_label
)
from simple_theme import LIGHT, DARK, stylesheet
from ui_config import theme_mode_from_combo_text, AUTO_LOCK_PASSPHRASE_KEY
from simple_mode import load_simple_mode, save_simple_mode, describe_unsimplified

logger = logging.getLogger(__name__)


class SimpleSettingsTab(QWidget):
    """Simple Mode Settings tab with card-based responsive grid UI."""
    theme_changed = pyqtSignal(str)
    theme_preview = pyqtSignal(str)  # Live preview while the user is still choosing
    simple_mode_changed = pyqtSignal(bool)
    base_currency_changed = pyqtSignal(str)
    data_modified = pyqtSignal()
    settings_changed = pyqtSignal()  # Emitted when any setting is saved
    tour_requested = pyqtSignal(str)  # "core" or "full"
    onboarding_test_requested = pyqtSignal()  # Temporary: replay first-run onboarding

    def __init__(self, ledger: GeneralLedger, parent=None, gl=None):
        super().__init__(parent)
        self.gl = gl or ledger
        self.is_dark_mode = False
        self._theme = LIGHT
        self._build()
        self.refresh()

    def _card(self, title: str = "", tooltip: str = ""):
        frame = QFrame()
        frame.setObjectName("HomeCard")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        if title:
            head = QHBoxLayout()
            label = QLabel(title.upper())
            label.setObjectName("CardTitle")
            head.addWidget(label)
            if tooltip:
                info = QLabel("ⓘ")
                info.setObjectName("CardInfo")
                info.setToolTip(tooltip)
                head.addWidget(info)
            head.addStretch()
            layout.addLayout(head)
        return frame, layout

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer.addWidget(scroll)

        page = QWidget()
        page.setObjectName("SettingsPage")
        scroll.setWidget(page)

        # Use grid layout for responsive 2-col -> 1-col
        self.grid = QVBoxLayout(page)
        self.grid.setContentsMargins(24, 20, 24, 24)
        self.grid.setSpacing(16)

        # ---- Title -----------------------------------------------------------
        title = QLabel("Settings")
        title.setObjectName("Greeting")
        self.grid.addWidget(title)

        # ---- Card 1: General -------------------------------------------------
        general_card, general_layout = self._card("General")
        self._build_general(general_layout)
        self.grid.addWidget(general_card)

        # ---- Card 2: Base Currency ------------------------------------------
        self.currency_card, currency_layout = self._card("Base Currency")
        self._build_currency(currency_layout)
        self.grid.addWidget(self.currency_card)

        # ---- Card 3: Security ------------------------------------------------
        security_card, security_layout = self._card("Security")
        self._build_security(security_layout)
        self.grid.addWidget(security_card)

        # ---- Card 4: Backup -------------------------------------------------
        import_card, import_layout = self._card("Backup")
        self._build_import_backup(import_layout)
        self.grid.addWidget(import_card)

        # ---- Card 5: Simple Mode --------------------------------------------
        self.mode_card, mode_layout = self._card("Simple Mode")
        self._build_simple_mode(mode_layout)
        self.grid.addWidget(self.mode_card)

        # ---- Card 5b: Tutorial ----------------------------------------------
        self.tutorial_card, tutorial_layout = self._card("Tutorial")
        self._build_tutorial(tutorial_layout)
        self.grid.addWidget(self.tutorial_card)

        # ---- Card 6: Price Fetch (if ledger available) ----------------------
        self.price_card = None
        if self.gl is not None:
            self.price_card, self.price_layout = self._card("Online Prices")
            self._build_price_fetch(self.price_layout)
            self.grid.addWidget(self.price_card)

        # ---- Save Button (sticky at bottom) ---------------------------------
        save_row = QHBoxLayout()
        save_row.addStretch()
        self.save_btn = QPushButton("Save Settings")
        self.save_btn.setObjectName("PrimaryButton")
        self.save_btn.clicked.connect(self._save_settings)
        save_row.addWidget(self.save_btn)
        self.grid.addLayout(save_row)
        self.grid.addStretch()

    def _build_general(self, layout: QVBoxLayout):
        # Theme
        row = QHBoxLayout()
        row.addWidget(QLabel("Theme:"))
        self.theme_combo = ThemedComboBox()
        self.theme_combo.addItems(["Light Mode", "Dark Mode", "System Default"])
        self.theme_combo.currentIndexChanged.connect(self._emit_theme_preview)
        row.addWidget(self.theme_combo, 1)
        layout.addLayout(row)

        # Date Format
        row = QHBoxLayout()
        row.addWidget(QLabel("Date Format:"))
        self.date_format_combo = ThemedComboBox()
        self.date_format_combo.addItems(["YYYY-MM-DD", "MM/DD/YYYY", "DD/MM/YYYY"])
        row.addWidget(self.date_format_combo, 1)
        layout.addLayout(row)

    def _build_currency(self, layout: QVBoxLayout):
        row = QHBoxLayout()
        row.addWidget(QLabel("Base Currency:"))
        self.currency_combo = ThemedComboBox()
        for code, symbol in BASE_CURRENCY_CHOICES:
            self.currency_combo.addItem(_currency_label(code, symbol), code)
        row.addWidget(self.currency_combo, 1)
        layout.addLayout(row)

        self.currency_help = QLabel("")
        self.currency_help.setWordWrap(True)
        self.currency_help.setObjectName("Muted")
        layout.addWidget(self.currency_help)

    def _build_security(self, layout: QVBoxLayout):
        self.auto_lock_check = QCheckBox("Auto-lock after inactivity")
        self.auto_lock_check.setChecked(True)
        layout.addWidget(self.auto_lock_check)

        row = QHBoxLayout()
        row.addWidget(QLabel("Lock Timeout:"))
        self.lock_timeout_combo = ThemedComboBox()
        self.lock_timeout_combo.addItems(["5 minutes", "10 minutes", "15 minutes", "30 minutes"])
        row.addWidget(self.lock_timeout_combo, 1)
        layout.addLayout(row)

        self.auto_lock_passphrase_check = QCheckBox(
            "Require passphrase after auto-lock (ignore saved keyring)")
        self.auto_lock_passphrase_check.setChecked(True)
        self.auto_lock_passphrase_check.setToolTip(
            "On: an auto-lock can only be cleared with your passphrase, and a "
            "relaunch while locked asks for it too. Off: the OS keyring may "
            "open the app, as it already does on a normal launch.")
        layout.addWidget(self.auto_lock_passphrase_check)

    def _build_import_backup(self, layout: QVBoxLayout):
        self.auto_categorize_check = QCheckBox("Auto-categorize transactions using rules")
        self.auto_categorize_check.setChecked(True)
        layout.addWidget(self.auto_categorize_check)

        row = QHBoxLayout()
        row.addWidget(QLabel("Default Import Account:"))
        self.default_import_account = ThemedComboBox()
        self.default_import_account.addItems(["Auto-detect", "Checking Account", "Credit Card"])
        row.addWidget(self.default_import_account, 1)
        layout.addLayout(row)

        self.backup_location_btn = QPushButton("Change Backup Location...")
        self.backup_location_btn.setObjectName("SecondaryButton")
        self.backup_location_btn.clicked.connect(self._change_backup_location)
        layout.addWidget(self.backup_location_btn)

    def _build_simple_mode(self, layout: QVBoxLayout):
        self.simple_mode_check = QCheckBox("Show the simplified view of CogniFinance")
        self.simple_mode_check.toggled.connect(self._on_simple_mode_toggled)
        layout.addWidget(self.simple_mode_check)

        self.simple_mode_status = QLabel("")
        self.simple_mode_status.setWordWrap(True)
        self.simple_mode_status.setObjectName("Muted")
        layout.addWidget(self.simple_mode_status)

        self.show_reconcile_check = QCheckBox("Show Reconciliation tab")
        self.show_reconcile_check.setChecked(True)
        layout.addWidget(self.show_reconcile_check)

    def _build_tutorial(self, layout: QVBoxLayout):
        self.tour_core_button = QPushButton("Take the 2-minute tour")
        self.tour_core_button.setObjectName("SecondaryButton")
        self.tour_core_button.setToolTip(
            "A hands-on walk through the simple view, using practice data.")
        self.tour_core_button.clicked.connect(
            lambda: self.tour_requested.emit("core"))
        layout.addWidget(self.tour_core_button)

        self.tour_full_button = QPushButton("Take the full tour")
        self.tour_full_button.setObjectName("SecondaryButton")
        self.tour_full_button.setToolTip(
            "Every screen and control in the simple view, hands-on.")
        self.tour_full_button.clicked.connect(
            lambda: self.tour_requested.emit("full"))
        layout.addWidget(self.tour_full_button)

        self.tour_pro_label = QLabel("Pro Mode tour \u2014 work in progress")
        self.tour_pro_label.setObjectName("Muted")
        layout.addWidget(self.tour_pro_label)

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
        layout.addWidget(self.onboarding_test_button)

    def _build_price_fetch(self, layout: QVBoxLayout):
        # Import here to avoid circular dependency
        from price_fetch_settings import PriceFetchSettingsGroup
        self.price_fetch_group = PriceFetchSettingsGroup(self.gl)
        layout.addWidget(self.price_fetch_group)

    # ============================================================
    # Actions
    # ============================================================
    def _change_backup_location(self):
        from PyQt6.QtWidgets import QFileDialog, QMessageBox
        from config import BACKUP_DIR
        path = QFileDialog.getExistingDirectory(self, "Choose Backup Location", str(BACKUP_DIR))
        if path:
            try:
                import ui_config
                ui_config.update_section("settings", {"backup_location": path})
                QMessageBox.information(self, "Backup Location Changed", f"Backups will now be saved to:\n{path}")
            except Exception as e:
                QMessageBox.warning(self, "Error", f"Could not save backup location:\n{e}")

    def _on_simple_mode_toggled(self, checked: bool):
        self._refresh_simple_mode_status()
        self.simple_mode_changed.emit(bool(checked))

    def _refresh_simple_mode_status(self):
        self.simple_mode_status.setText(describe_unsimplified())

    # ============================================================
    # Persistence
    # ============================================================
    def _collect_widgets(self) -> Dict:
        return {
            "date_format": self.date_format_combo,
            "auto_lock": self.auto_lock_check,
            "lock_timeout": self.lock_timeout_combo,
            AUTO_LOCK_PASSPHRASE_KEY: self.auto_lock_passphrase_check,
            "auto_categorize": self.auto_categorize_check,
            "default_import_account": self.default_import_account,
        }

    def _emit_theme_preview(self, _index: int = 0):
        """Emit the theme the user is browsing, without persisting it."""
        self.theme_preview.emit(
            theme_mode_from_combo_text(self.theme_combo.currentText()))

    def _save_settings(self):
        """Save settings and emit theme change signal."""
        if not self._apply_base_currency():
            return
        try:
            values = collect_settings_section(self._collect_widgets())
            save_settings_section("settings", values)
        except Exception as e:
            from PyQt6.QtWidgets import QMessageBox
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

        from PyQt6.QtWidgets import QMessageBox
        QMessageBox.information(self, "Settings Saved",
            "Settings have been saved successfully.\n\n"
            "Note: Some settings may require restarting the application.")
        self.data_modified.emit()

    def _apply_base_currency(self) -> bool:
        ok, msg = apply_base_currency(self.gl, self.currency_combo, self.currency_help)
        if not ok:
            from PyQt6.QtWidgets import QMessageBox
            QMessageBox.warning(self, "Base Currency Not Changed", msg)
            self.refresh_currency()
            return False
        if ok and msg:  # msg is empty on no-change, non-empty on actual change
            self.refresh_currency()
            code = self.currency_combo.currentData()
            if code and isinstance(code, str):
                self.base_currency_changed.emit(code)
        return True

    def refresh_currency(self):
        """Re-read the base currency from the ledger and set the lock state."""
        if self.gl is None:
            self.currency_combo.setEnabled(False)
            self.currency_help.setText("Open a ledger to set the base currency.")
            return
        code = self.gl.get_base_currency()
        idx = self.currency_combo.findData(code)
        if idx < 0:
            self.currency_combo.addItem(_currency_label(code), code)
            idx = self.currency_combo.findData(code)
        self.currency_combo.blockSignals(True)
        self.currency_combo.setCurrentIndex(idx)
        self.currency_combo.blockSignals(False)

        locked = self.gl is not None and bool(getattr(self.gl, "transactions", None))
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

    # ============================================================
    # Theme & Refresh
    # ============================================================
    def set_dark_mode(self, is_dark: bool):
        self.is_dark_mode = bool(is_dark)
        self._theme = DARK if is_dark else LIGHT
        self._apply_theme()
        self.refresh()

    def _apply_theme(self):
        self.setStyleSheet(stylesheet(self._theme, "SettingsPage"))
        for combo in self.findChildren(ThemedComboBox):
            combo.set_dark_theme(self.is_dark_mode)
        if self.price_card is not None and hasattr(self, 'price_fetch_group'):
            self.price_fetch_group.set_dark_mode(self.is_dark_mode)

    def refresh(self):
        self._apply_theme()
        self._load_settings()
        self.refresh_currency()
        self._refresh_simple_mode_status()

    def _load_settings(self):
        """Apply saved values from ui_config.json."""
        widgets = self._collect_widgets()
        load_settings_section(self.gl, "settings", widgets, self.currency_combo, self.currency_help)
        # Simple mode
        self.simple_mode_check.blockSignals(True)
        self.simple_mode_check.setChecked(load_simple_mode())
        self.simple_mode_check.blockSignals(False)
        # Price fetch
        if hasattr(self, 'price_fetch_group') and self.price_fetch_group is not None:
            self.price_fetch_group.reload()