"""
simple_sync_tab.py ver 0.1
For CogniFinance ver 0.9.73

Simple Mode's Mobile Sync screen. Card-based layout wrapping the
full sync functionality. Same engine as Pro; only presentation changes.
"""
import io
import json
import logging
import threading
import urllib.error
import urllib.request
import time
import qrcode

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFont, QPixmap, QImage, QCursor
from PyQt6.QtWidgets import (
    QWidget, QFrame, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QTextEdit, QScrollArea, QSizePolicy,
)

from ledger import GeneralLedger
from desktop_sync_server import CogniSyncServer
from protocol import make_pairing_code
from sync_tab import SyncTab
from simple_theme import LIGHT, DARK, stylesheet
from settings_tab import ThemedComboBox

logger = logging.getLogger(__name__)


class SimpleSyncTab(QWidget):
    """Simple Mode Mobile Sync tab with card-based UI."""
    data_synced = pyqtSignal()
    data_modified = pyqtSignal()

    def __init__(self, ledger: GeneralLedger, parent=None):
        super().__init__(parent)
        self.gl = ledger
        self.is_dark_mode = False
        self._theme = LIGHT
        # Embed Pro SyncTab for logic reuse
        self._sync_tab = SyncTab(ledger, parent=self)
        # Hide the embedded tab's native UI; we'll proxy its widgets
        self._sync_tab.setVisible(False)
        self._build()
        self._wire_signals()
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
        outer.addWidget(scroll)

        page = QWidget()
        page.setObjectName("SyncPage")
        scroll.setWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 20, 24, 24)
        layout.setSpacing(16)

        # ---- Title -----------------------------------------------------------
        title = QLabel("Mobile Sync")
        title.setObjectName("Greeting")
        layout.addWidget(title)

        # ---- Card 1: Server Status ------------------------------------------
        server_card, server_layout = self._card("Server Status")
        self.sync_state_label = QLabel("Stopped")
        self.sync_state_label.setFont(QFont("Monospace", 10))
        server_layout.addWidget(self.sync_state_label)

        self.sync_address_label = QLabel("—")
        server_layout.addWidget(self.sync_address_label)

        # Pairing code with copy button
        pairing_row = QHBoxLayout()
        pairing_row.addWidget(QLabel("Pairing code:"))
        self.sync_pairing_label = QLabel("—")
        self.sync_pairing_label.setFont(QFont("Monospace", 14))
        self.sync_pairing_label.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.sync_pairing_label.setToolTip("Click to copy")
        pairing_row.addWidget(self.sync_pairing_label)
        copy_btn = QPushButton("Copy")
        copy_btn.setObjectName("SecondaryButton")
        copy_btn.setFixedWidth(60)
        copy_btn.clicked.connect(self._copy_pairing_code)
        pairing_row.addWidget(copy_btn)
        pairing_row.addStretch()
        server_layout.addLayout(pairing_row)

        self.sync_fingerprint_label = QLabel("—")
        self.sync_fingerprint_label.setFont(QFont("Monospace", 9))
        server_layout.addWidget(self.sync_fingerprint_label)
        layout.addWidget(server_card)

        # ---- Card 2: QR Code (Hero) -----------------------------------------
        qr_card, qr_layout = self._card("Scan QR Code", "Scan with the Android companion app")
        self.sync_qr_label = QLabel("Start Mobile Sync to generate a QR code.")
        self.sync_qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.sync_qr_label.setMinimumSize(200, 200)
        self.sync_qr_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        qr_layout.addWidget(self.sync_qr_label, 1)

        # Start/Stop buttons inside QR card
        controls = QHBoxLayout()
        self.sync_start_button = QPushButton("Start Mobile Sync")
        self.sync_start_button.setObjectName("PrimaryButton")
        self.sync_start_button.clicked.connect(self._start_mobile_sync)
        controls.addWidget(self.sync_start_button)

        self.sync_stop_button = QPushButton("Stop Sync Server")
        self.sync_stop_button.setObjectName("SecondaryButton")
        self.sync_stop_button.clicked.connect(self._stop_sync)
        self.sync_stop_button.setEnabled(False)
        controls.addWidget(self.sync_stop_button)
        controls.addStretch()
        qr_layout.addLayout(controls)
        layout.addWidget(qr_card, 2)

        # ---- Card 3: Sync Status --------------------------------------------
        status_card, status_layout = self._card("Sync Status")
        self.sync_handshake_label = QLabel("Handshake: —")
        self.sync_peer_label = QLabel("Phone identity: —")
        self.sync_last_cursor_label = QLabel("Last sync cursor: —")
        self.sync_accounts_label = QLabel("Unknown accounts: none")
        self.sync_held_label = QLabel("Held transactions: 0")

        # 2-col grid for status
        grid = QHBoxLayout()
        left_col = QVBoxLayout()
        left_col.addWidget(self.sync_handshake_label)
        left_col.addWidget(self.sync_peer_label)
        left_col.addWidget(self.sync_last_cursor_label)
        right_col = QVBoxLayout()
        right_col.addWidget(self.sync_accounts_label)
        right_col.addWidget(self.sync_held_label)
        grid.addLayout(left_col, 1)
        grid.addLayout(right_col, 1)
        status_layout.addLayout(grid)

        # Action buttons
        action_row = QHBoxLayout()
        self.sync_create_account_button = QPushButton("Create Missing Account(s)")
        self.sync_create_account_button.setObjectName("SecondaryButton")
        self.sync_create_account_button.clicked.connect(self._create_sync_accounts)
        self.sync_create_account_button.setEnabled(False)
        action_row.addWidget(self.sync_create_account_button)

        self.sync_reprocess_button = QPushButton("Reprocess Held Transactions")
        self.sync_reprocess_button.setObjectName("SecondaryButton")
        self.sync_reprocess_button.clicked.connect(self._reprocess_sync_transactions)
        self.sync_reprocess_button.setEnabled(False)
        action_row.addWidget(self.sync_reprocess_button)
        action_row.addStretch()
        status_layout.addLayout(action_row)
        layout.addWidget(status_card)

        # ---- Card 4: Sync Log (Collapsible) ---------------------------------
        self.log_card, log_layout = self._card("Sync Log", "Click to expand/collapse")
        self.log_card.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.log_card.mousePressEvent = lambda e: self._toggle_log()

        self.sync_log = QTextEdit()
        self.sync_log.setReadOnly(True)
        self.sync_log.setFont(QFont("Monospace", 9))
        self.sync_log.setPlaceholderText("Sync events will appear here.")
        self.sync_log.setVisible(False)  # Start collapsed
        log_layout.addWidget(self.sync_log)

        self._log_expanded = False
        layout.addWidget(self.log_card)
        layout.addStretch()

    def _wire_signals(self):
        # Proxy signals from embedded SyncTab
        self._sync_tab.data_synced.connect(self.data_synced.emit)
        # SyncTab doesn't have data_modified, but we emit our own after changes

    def _toggle_log(self):
        self._log_expanded = not self._log_expanded
        self.sync_log.setVisible(self._log_expanded)
        self.log_card.setMinimumHeight(200 if self._log_expanded else 60)

    def _copy_pairing_code(self):
        text = self.sync_pairing_label.text()
        if text and text != "—":
            from PyQt6.QtWidgets import QApplication
            QApplication.clipboard().setText(text)

    # ============================================================
    # Public API (match SyncTab interface for parent callbacks)
    # ============================================================
    def set_start_button_enabled(self, enabled: bool):
        self.sync_start_button.setEnabled(enabled)
        if enabled:
            self.sync_start_button.setToolTip("Start Mobile Sync")
        else:
            self.sync_start_button.setToolTip("Sync temporarily locked: Background system audit in progress (~1 min).")

    def stop_sync(self):
        self._stop_sync()

    # ============================================================
    # Internal Sync Logic (delegated to embedded SyncTab)
    # ============================================================
    def _append_sync_log(self, message: str):
        self.sync_log.append(message)
        logger.info(message)

    def _render_sync_qr(self, payload: dict):
        try:
            qr = qrcode.QRCode(version=None, box_size=8, border=4)
            qr.add_data(json.dumps(payload, separators=(",", ":"), sort_keys=True))
            qr.make(fit=True)
            image = qr.make_image(fill_color="black", back_color="white").convert("RGB")
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            qimage = QImage.fromData(buffer.getvalue(), "PNG")
            pixmap = QPixmap.fromImage(qimage)
            self._sync_qr_pixmap = pixmap
            self._resize_sync_qr()
        except Exception as e:
            logger.warning(f"QR render failed: {e}")

    def _resize_sync_qr(self):
        if not hasattr(self, '_sync_qr_pixmap') or self._sync_qr_pixmap is None or self._sync_qr_pixmap.isNull():
            return
        available = self.sync_qr_label.size()
        margin = 12
        width = max(1, available.width() - margin * 2)
        height = max(1, available.height() - margin * 2)
        size = min(width, height)
        self.sync_qr_label.setPixmap(
            self._sync_qr_pixmap.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.FastTransformation)
        )

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_sync_qr()

    def _start_mobile_sync(self):
        self._sync_tab.start_mobile_sync()
        self._sync_ui_from_embedded()

    def _stop_sync(self):
        self._sync_tab.stop_sync()
        self._sync_ui_from_embedded()

    def _sync_ui_from_embedded(self):
        """Copy UI state from embedded SyncTab to our styled widgets."""
        self.sync_state_label.setText(self._sync_tab.sync_state_label.text())
        self.sync_address_label.setText(self._sync_tab.sync_address_label.text())
        self.sync_pairing_label.setText(self._sync_tab.sync_pairing_label.text())
        self.sync_fingerprint_label.setText(self._sync_tab.sync_fingerprint_label.text())
        self.sync_handshake_label.setText(self._sync_tab.sync_handshake_label.text())
        self.sync_peer_label.setText(self._sync_tab.sync_peer_label.text())
        self.sync_last_cursor_label.setText(self._sync_tab.sync_last_cursor_label.text())
        self.sync_accounts_label.setText(self._sync_tab.sync_accounts_label.text())
        self.sync_held_label.setText(self._sync_tab.sync_held_label.text())
        self.sync_create_account_button.setEnabled(self._sync_tab.sync_create_account_button.isEnabled())
        self.sync_reprocess_button.setEnabled(self._sync_tab.sync_reprocess_button.isEnabled())
        self.sync_start_button.setEnabled(self._sync_tab.sync_start_button.isEnabled())
        self.sync_stop_button.setEnabled(self._sync_tab.sync_stop_button.isEnabled())

        # Copy QR pixmap if available
        if hasattr(self._sync_tab, '_sync_qr_pixmap') and self._sync_tab._sync_qr_pixmap:
            self._sync_qr_pixmap = self._sync_tab._sync_qr_pixmap
            self._resize_sync_qr()

        # Copy log content
        self.sync_log.setPlainText(self._sync_tab.sync_log.toPlainText())

    def _create_sync_accounts(self):
        self._sync_tab.create_sync_accounts()
        self._sync_ui_from_embedded()
        self.data_modified.emit()

    def _reprocess_sync_transactions(self):
        self._sync_tab.reprocess_sync_transactions()
        self._sync_ui_from_embedded()
        self.data_modified.emit()

    # ============================================================
    # Theme & Refresh
    # ============================================================
    def set_dark_mode(self, is_dark: bool):
        self.is_dark_mode = bool(is_dark)
        self._theme = DARK if is_dark else LIGHT
        self._apply_theme()
        # Propagate to embedded SyncTab if it gets set_dark_mode
        if hasattr(self._sync_tab, 'set_dark_mode'):
            self._sync_tab.set_dark_mode(is_dark)
        self.refresh()

    def _apply_theme(self):
        self.setStyleSheet(stylesheet(self._theme, "SyncPage"))
        # Update any ThemedComboBox instances
        for combo in self.findChildren(ThemedComboBox):
            combo.set_dark_theme(self.is_dark_mode)

    def refresh(self):
        self._apply_theme()
        self._sync_ui_from_embedded()