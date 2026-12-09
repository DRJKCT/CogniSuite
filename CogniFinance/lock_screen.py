"""
lock_screen.py ver 0.1
For CogniFinance ver 0.9.73

The screen the app shows while it is locked.

An opaque widget inside the main window that covers every tab, the sidebar
and the status bar. It is the only thing visible while locked, so the last
working screen cannot leak to whoever brings the window back up. The
passphrase is checked here and the OS keyring is never consulted: a lock the
keyring can satisfy is not a lock. The caller decides whether to offer the
"save to keyring" box at all (it is only offered when the user has turned
that strictness off).

Failed attempts use the same persisted lockout as the startup dialog, so
restarting the app does not reset the backoff.
"""
import logging
import time
from datetime import datetime
from typing import Callable, Optional, Tuple

from PyQt6.QtCore import QTimer, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

logger = logging.getLogger(__name__)

#: Seconds added per failed attempt (same policy as UnlockDialog in main.py).
LOCKOUT_BASE_SECONDS = 5

#: The screensaver panel fills this fraction of the app window.
PANEL_FRACTION = 0.85


# main.py owns the lockout file and the passphrase checks; importing it at
# module import time would close a cycle (main -> ui_main -> lock_screen).
# The indirection also lets tests keep the real lockout file out of reach.
def _load_lockout() -> dict:
    from main import load_lockout_state
    return load_lockout_state()


def _save_lockout(attempts: int, locked_until: float) -> None:
    from main import save_lockout_state
    save_lockout_state(attempts, locked_until)


def _clear_lockout() -> None:
    from main import clear_lockout_state
    clear_lockout_state()


def default_verify(passphrase: str) -> Tuple[bool, bool]:
    """(ok, used_recovery) for one typed passphrase."""
    from crypto_envelope import unlock_with_primary, unlock_with_recovery

    passphrase = (passphrase or "").strip()
    if not passphrase:
        return False, False
    try:
        unlock_with_primary(passphrase)
        return True, False
    except Exception:
        pass
    try:
        unlock_with_recovery(passphrase)
        return True, True
    except Exception:
        return False, False


class LockScreen(QWidget):
    """Opaque lock widget; emits ``unlocked(passphrase, used_recovery)``."""

    unlocked = pyqtSignal(str, bool)
    quit_requested = pyqtSignal()

    def __init__(self, parent=None,
                 verify: Optional[Callable[[str], Tuple[bool, bool]]] = None,
                 allow_save_to_keyring: bool = False):
        super().__init__(parent)
        self._verify = verify or default_verify
        self.attempts = 0
        self.remaining_seconds = 0
        self._locked = False
        self.save_to_keyring = False
        self._allow_save_to_keyring = bool(allow_save_to_keyring)

        self.setObjectName("LockScreen")
        self.setAutoFillBackground(True)
        self.setStyleSheet(
            "#LockScreen { background-color: #0b0d11; }"
            "QFrame#LockPanel { background-color: #171b21;"
            " border: 1px solid #2d333c; border-radius: 12px; }"
            "QLabel { color: #e7e9ee; }"
            "QLabel#LockMuted { color: #9aa2ad; }"
            "QLineEdit { background:#20242b; color:#e7e9ee;"
            " border:1px solid #3a4048; border-radius:4px; padding:6px; }"
            "QPushButton { background:#2d333c; color:#e7e9ee; border:none;"
            " border-radius:4px; padding:7px 14px; }"
            "QPushButton#LockPrimary { background:#2f6fed; color:white; }"
            "QPushButton:disabled { color:#6b7280; }"
            "QCheckBox { color:#9aa2ad; }"
        )

        # The panel is the screensaver: a fraction of the app window, centred
        # on an opaque backdrop. Sizing it from the window (never from the
        # screen) is what keeps it from extending past the app it belongs to.
        self.panel = QFrame(self)
        self.panel.setObjectName("LockPanel")
        self.panel.setAutoFillBackground(True)

        layout = QVBoxLayout(self.panel)
        layout.setContentsMargins(40, 32, 40, 32)
        layout.setSpacing(10)
        layout.addStretch(1)

        self.clock_label = QLabel("")
        self.clock_label.setStyleSheet("font-size: 44px; font-weight: 700;")
        layout.addWidget(self.clock_label)

        self.date_label = QLabel("")
        self.date_label.setObjectName("LockMuted")
        layout.addWidget(self.date_label)

        title = QLabel("CogniFinance is locked")
        title.setStyleSheet("font-size: 18px; font-weight: 700;")
        layout.addWidget(title)

        self.status_label = QLabel("Enter your passphrase to continue.")
        self.status_label.setObjectName("LockMuted")
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)

        self.passphrase_edit = QLineEdit()
        self.passphrase_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.passphrase_edit.setPlaceholderText("Passphrase")
        self.passphrase_edit.returnPressed.connect(self.submit)
        layout.addWidget(self.passphrase_edit)

        self.save_wallet_cb = QCheckBox(
            "Save passphrase to OS keyring (Keychain/KWallet/etc.)")
        self.save_wallet_cb.setChecked(False)
        self.save_wallet_cb.setVisible(self._allow_save_to_keyring)
        layout.addWidget(self.save_wallet_cb)

        buttons = QHBoxLayout()
        self.quit_button = QPushButton("Quit")
        self.quit_button.clicked.connect(self._on_quit)
        self.unlock_button = QPushButton("Unlock")
        self.unlock_button.setObjectName("LockPrimary")
        self.unlock_button.setDefault(True)
        self.unlock_button.clicked.connect(self.submit)
        buttons.addStretch(1)
        buttons.addWidget(self.quit_button)
        buttons.addWidget(self.unlock_button)
        layout.addLayout(buttons)

        hint = QLabel("Your books stay closed until the passphrase is entered.")
        hint.setObjectName("LockMuted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch(1)

        self.countdown_timer = QTimer(self)
        self.countdown_timer.timeout.connect(self._tick)

        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._update_clock)
        self._update_clock()

        self._resume_previous_lockout()

    # ------------------------------------------------------------------ api
    def _update_clock(self) -> None:
        now = datetime.now()
        self.clock_label.setText(now.strftime("%H:%M"))
        self.date_label.setText(now.strftime("%A, %B %d, %Y"))

    def _place_panel(self) -> None:
        """Centre the panel at PANEL_FRACTION of the lock surface."""
        width = max(1, int(self.width() * PANEL_FRACTION))
        height = max(1, int(self.height() * PANEL_FRACTION))
        self.panel.setGeometry((self.width() - width) // 2,
                               (self.height() - height) // 2,
                               width, height)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_panel()

    @property
    def allow_save_to_keyring(self) -> bool:
        return self._allow_save_to_keyring

    def set_allow_save_to_keyring(self, allowed: bool) -> None:
        """The Settings option decides whether the keyring box is offered."""
        self._allow_save_to_keyring = bool(allowed)
        self.save_wallet_cb.setVisible(self._allow_save_to_keyring)

    def cover(self) -> None:
        """Fill the parent window, centre the panel, and take focus."""
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self._place_panel()
        self._update_clock()
        self._clock_timer.start(15000)
        self.show()
        self.raise_()
        self.passphrase_edit.setFocus()

    def submit(self) -> None:
        """Check the typed passphrase; unlock, or record the failure."""
        if self._locked:
            return
        passphrase = self.passphrase_edit.text().strip()
        if not passphrase:
            self.status_label.setText("Passphrase cannot be empty.")
            return

        self.status_label.setText("Checking passphrase...")
        ok, used_recovery = self._verify(passphrase)
        if ok:
            self.save_to_keyring = self.save_wallet_cb.isChecked()
            try:
                _clear_lockout()
            except Exception:
                logger.warning("Could not clear the lockout state", exc_info=True)
            self.passphrase_edit.clear()
            self.status_label.setText("")
            self._clock_timer.stop()
            self.hide()
            self.unlocked.emit(passphrase, bool(used_recovery))
            return

        self.passphrase_edit.clear()
        self.attempts += 1
        self.remaining_seconds = LOCKOUT_BASE_SECONDS * self.attempts
        try:
            _save_lockout(self.attempts, time.time() + self.remaining_seconds)
        except Exception:
            logger.warning("Could not persist the lockout state", exc_info=True)
        self.status_label.setText(
            f"Wrong passphrase. Try again in {self.remaining_seconds} seconds.")
        self._start_lockout()

    # -------------------------------------------------------------- locking
    def _resume_previous_lockout(self) -> None:
        try:
            state = _load_lockout()
            self.attempts = int(state.get("attempts", 0))
            remaining = float(state.get("locked_until", 0)) - time.time()
        except Exception:
            self.attempts, remaining = 0, 0
        if remaining > 0:
            self.remaining_seconds = int(remaining) + 1
            self.status_label.setText(
                f"Wrong passphrase. Try again in {self.remaining_seconds} seconds.")
            self._start_lockout()

    def _start_lockout(self) -> None:
        self._locked = True
        self.passphrase_edit.setEnabled(False)
        self.unlock_button.setEnabled(False)
        self.quit_button.setEnabled(False)
        self.countdown_timer.start(1000)

    def _tick(self) -> None:
        self.remaining_seconds -= 1
        if self.remaining_seconds > 0:
            self.status_label.setText(
                f"Wrong passphrase. Try again in {self.remaining_seconds} seconds.")
            return
        self.countdown_timer.stop()
        self._locked = False
        self.passphrase_edit.setEnabled(True)
        self.unlock_button.setEnabled(True)
        self.quit_button.setEnabled(True)
        self.status_label.setText("Enter your passphrase to continue.")
        self.passphrase_edit.setFocus()

    def _on_quit(self) -> None:
        self.quit_requested.emit()
