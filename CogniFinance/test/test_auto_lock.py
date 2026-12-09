"""
test_auto_lock.py -- the hardened auto-lock.

The report: with the OS keyring on, auto-lock did not hold and no unlock
screen was seen. Diagnosis showed the window-level activity filter never
sees input inside child widgets, so the idle timer is wrong, and nothing
guarantees the lock screen appears or that a relaunch cannot use the
keyring. These tests pin the replacement behaviour:

  * a lock screen that covers the whole window (no book data behind it);
  * an activity monitor installed on the application, so typing in a table
    or an editor counts as activity;
  * a settings option that keeps the keyring out of auto-lock, and a marker
    that makes the next launch ask for the passphrase too;
  * locking lands on the mode's home screen before the ledger is closed.
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt6")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from types import SimpleNamespace

from PyQt6.QtCore import QEvent, QObject, QTimer, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QLineEdit, QMainWindow, QWidget


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def isolated_lockout(monkeypatch):
    """Keep the real lockout file and the main module out of every test."""
    import lock_screen

    state = {"attempts": 0, "locked_until": 0.0}
    monkeypatch.setattr(lock_screen, "_load_lockout", lambda: dict(state))
    monkeypatch.setattr(lock_screen, "_save_lockout",
                        lambda attempts, until: state.update(
                            attempts=attempts, locked_until=until))
    monkeypatch.setattr(lock_screen, "_clear_lockout",
                        lambda: state.update(attempts=0, locked_until=0.0))
    return state


# --------------------------------------------------------------- lock screen
def test_lock_screen_covers_the_whole_window(app):
    import lock_screen

    parent = QWidget()
    parent.resize(800, 600)
    parent.show()
    screen = lock_screen.LockScreen(parent, verify=lambda _p: (False, False))
    screen.cover()

    assert screen.isVisible()
    assert screen.geometry() == parent.rect()
    assert "background" in screen.styleSheet().lower()
    parent.close()


def test_the_screensaver_panel_is_a_percentage_of_the_window(app):
    """The lock surface must never be wider than the window it covers."""
    import lock_screen

    parent = QWidget()
    parent.resize(800, 600)
    parent.show()
    screen = lock_screen.LockScreen(parent, verify=lambda _p: (False, False))
    screen.cover()

    assert screen.geometry() == parent.rect()
    panel = screen.panel
    assert panel.width() <= screen.width() and panel.height() <= screen.height()
    assert abs(panel.width() - int(screen.width() * lock_screen.PANEL_FRACTION)) <= 1
    assert abs(panel.height() - int(screen.height() * lock_screen.PANEL_FRACTION)) <= 1
    assert abs(panel.x() - (screen.width() - panel.width()) // 2) <= 1
    assert abs(panel.y() - (screen.height() - panel.height()) // 2) <= 1
    parent.close()


def test_the_screensaver_shows_a_clock_and_date(app):
    import lock_screen

    parent = QWidget()
    screen = lock_screen.LockScreen(parent, verify=lambda _p: (False, False))
    screen.cover()

    assert ":" in screen.clock_label.text()
    assert screen.date_label.text().strip()
    parent.close()


def test_the_panel_shrinks_with_the_window(app):
    import lock_screen

    parent = QWidget()
    parent.resize(800, 600)
    parent.show()
    screen = lock_screen.LockScreen(parent, verify=lambda _p: (False, False))
    screen.cover()

    parent.resize(400, 300)
    screen.setGeometry(parent.rect())

    assert screen.panel.width() <= screen.width()
    assert screen.panel.width() == int(screen.width() * lock_screen.PANEL_FRACTION)
    parent.close()


def test_wrong_passphrase_keeps_the_lock_screen_up(app):
    import lock_screen

    parent = QWidget()
    parent.resize(400, 300)
    parent.show()
    screen = lock_screen.LockScreen(parent, verify=lambda _p: (False, False))
    screen.cover()
    screen.passphrase_edit.setText("not the passphrase")
    screen.submit()

    assert screen.isVisible(), "a wrong passphrase must not dismiss the lock"
    assert "wrong" in screen.status_label.text().lower()
    assert screen.attempts == 1
    parent.close()


def test_correct_passphrase_emits_unlocked_and_hides(app):
    import lock_screen

    parent = QWidget()
    parent.resize(400, 300)
    parent.show()
    screen = lock_screen.LockScreen(parent, verify=lambda p: (p == "right", False))
    screen.cover()
    heard = []
    screen.unlocked.connect(lambda p, r: heard.append((p, r)))

    screen.passphrase_edit.setText("right")
    screen.submit()

    assert heard == [("right", False)]
    assert not screen.isVisible()
    parent.close()


def test_quit_button_signals_quit(app):
    import lock_screen

    parent = QWidget()
    screen = lock_screen.LockScreen(parent, verify=lambda _p: (False, False))
    heard = []
    screen.quit_requested.connect(lambda: heard.append("quit"))
    screen.quit_button.click()
    assert heard == ["quit"]


# ------------------------------------------------------------ keyring policy
def test_the_keyring_is_skipped_only_while_locked_and_required(app):
    import ui_config

    required = {ui_config.AUTO_LOCK_PASSPHRASE_KEY: True}
    allowed = {ui_config.AUTO_LOCK_PASSPHRASE_KEY: False}
    assert ui_config.should_use_keyring(required, locked=True) is False
    assert ui_config.should_use_keyring(required, locked=False) is True
    assert ui_config.should_use_keyring(allowed, locked=True) is True
    # Missing key means the secure default: the lock wins over the keyring.
    assert ui_config.should_use_keyring({}, locked=True) is False


def test_the_locked_marker_round_trips(app, tmp_path, monkeypatch):
    import ui_config

    monkeypatch.setattr(ui_config, "UI_CONFIG_PATH", tmp_path / "ui.json")
    assert ui_config.is_ledger_locked() is False
    ui_config.set_ledger_locked(True)
    assert ui_config.is_ledger_locked() is True
    ui_config.set_ledger_locked(False)
    assert ui_config.is_ledger_locked() is False


# -------------------------------------------------------------- activity tap
def test_typing_in_a_child_widget_counts_as_activity(app):
    import activity_monitor

    hits = []
    monitor = activity_monitor.ActivityMonitor(lambda: hits.append(1))
    monitor.install()
    try:
        win = QMainWindow()
        edit = QLineEdit()
        win.setCentralWidget(edit)
        win.show()
        QTest.keyClick(edit, Qt.Key.Key_A)
        QTest.mouseClick(edit, Qt.MouseButton.LeftButton)
        win.close()
    finally:
        monitor.uninstall()

    assert hits, "activity inside a child widget must reset the idle timer"


def test_the_monitor_stops_counting_after_uninstall(app):
    import activity_monitor

    hits = []
    monitor = activity_monitor.ActivityMonitor(lambda: hits.append(1))
    monitor.install()
    monitor.uninstall()
    win = QMainWindow()
    edit = QLineEdit()
    win.setCentralWidget(edit)
    win.show()
    QTest.keyClick(edit, Qt.Key.Key_A)
    win.close()

    assert hits == []


def test_the_app_installs_the_monitor_when_auto_lock_is_on(app, monkeypatch):
    from ui_main import BudgetApp
    import ui_config

    class FakeApp(QObject):
        _is_locked = False
        _window_filter_installed = False

        def __init__(self):
            super().__init__()
            self.resets = 0
            self.gl = SimpleNamespace(dek_hex="ab" * 32)

        def _reset_auto_lock_timer(self):
            self.resets += 1

        def _trigger_auto_lock(self):
            self.resets += 100

    monkeypatch.setattr(ui_config, "load_section",
                        lambda _s: {"auto_lock": True, "lock_timeout": "10 minutes"})
    fake = FakeApp()
    BudgetApp._load_auto_lock_settings(fake)
    try:
        assert fake._activity_monitor.installed
        win = QMainWindow()
        edit = QLineEdit()
        win.setCentralWidget(edit)
        win.show()
        QTest.keyClick(edit, Qt.Key.Key_B)
        win.close()
        assert fake.resets >= 1, "activity anywhere must reach the idle timer"
    finally:
        fake._activity_monitor.uninstall()


# ------------------------------------------------------- landing and sequence
def test_landing_picks_the_home_screen_for_the_mode(app):
    from ui_main import BudgetApp

    spoken = []
    fake = SimpleNamespace(is_simple_mode=False,
                           _navigate_to_target=spoken.append)
    BudgetApp._land_on_home(fake)
    assert spoken == ["Overview"]

    fake.is_simple_mode = True
    BudgetApp._land_on_home(fake)
    assert spoken[-1] == "Simple Home"


def test_locking_lands_home_then_closes_then_shows_the_screen(app):
    from ui_main import BudgetApp

    order = []
    timer = QTimer()
    fake = SimpleNamespace(
        _is_locked=False,
        _tour_parts=None,
        _auto_lock_timer=timer,
        gl=SimpleNamespace(checkpoint=lambda: order.append("checkpoint"),
                           close=lambda: order.append("close")),
        _land_on_home=lambda: order.append("home"),
        _clear_sensitive_data=lambda: order.append("clear"),
        _set_ledger_locked=lambda locked: order.append(("marker", locked)),
        _show_lock_screen=lambda: order.append("screen"),
        _reset_auto_lock_timer=lambda: order.append("reset"),
    )
    BudgetApp._lock_now(fake)

    assert fake._is_locked is True
    assert order.index("home") < order.index("close"), \
        f"land on home before closing the ledger: {order}"
    assert order[-1] == "screen", f"the lock screen is last: {order}"
    assert ("marker", True) in order


def test_trigger_auto_lock_and_minimize_share_the_one_lock_path(app):
    from ui_main import BudgetApp

    hits = []
    fake = SimpleNamespace(_lock_now=lambda: hits.append(1))
    BudgetApp._trigger_auto_lock(fake)
    BudgetApp._lock_for_minimize(fake)
    assert hits == [1, 1]


def test_a_live_tour_is_never_locked_out_from_under_itself(app):
    from ui_main import BudgetApp

    reset = []
    fake = SimpleNamespace(
        _is_locked=False,
        _tour_parts={"overlay": object()},
        _reset_auto_lock_timer=lambda: reset.append(1),
    )
    BudgetApp._lock_now(fake)

    assert fake._is_locked is False
    assert reset, "the idle timer is pushed back instead of locking"


# --------------------------------------------------------------- settings row
def test_the_pro_settings_screen_exposes_the_option(app, monkeypatch):
    import ui_config
    import settings_tab

    monkeypatch.setattr(ui_config, "load_section", lambda _s: {})
    tab = settings_tab.SettingsTab(gl=None)
    assert "auto_lock_requires_passphrase" in tab._persisted_widgets()
    assert tab.auto_lock_passphrase_check.isChecked(), \
        "the secure default is on"


def test_the_simple_settings_screen_exposes_the_option(app, monkeypatch):
    import simple_mode
    import ui_config
    import simple_settings_tab

    monkeypatch.setattr(ui_config, "load_section", lambda _s: {})
    monkeypatch.setattr(simple_mode, "load_simple_mode", lambda: False)
    tab = simple_settings_tab.SimpleSettingsTab(None)
    assert "auto_lock_requires_passphrase" in tab._collect_widgets()
    assert tab.auto_lock_passphrase_check.isChecked()


def test_the_dead_backup_passphrase_option_is_gone(app, monkeypatch):
    """'Require passphrase for backups' was never read by any code."""
    import simple_mode
    import settings_tab
    import simple_settings_tab
    import ui_config

    monkeypatch.setattr(ui_config, "load_section", lambda _s: {})
    monkeypatch.setattr(simple_mode, "load_simple_mode", lambda: False)

    pro = settings_tab.SettingsTab(gl=None)
    simple = simple_settings_tab.SimpleSettingsTab(None)

    assert not hasattr(pro, "require_passphrase_backup")
    assert not hasattr(simple, "require_passphrase_backup")
    assert "require_passphrase_backup" not in settings_tab._SETTINGS_PERSISTED_KEYS
    assert "require_passphrase_backup" not in pro._persisted_widgets()
    assert "require_passphrase_backup" not in simple._collect_widgets()
