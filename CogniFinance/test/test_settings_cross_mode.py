"""
test_settings_cross_mode.py -- one shared settings section, two screens.

Both Settings screens persist to the same "settings" object in
ui_config.json, so a value saved in Simple Mode must be what Pro Mode shows,
and vice versa. The screens are built once at startup, so each one has to
re-read the section when it is shown; otherwise the second screen keeps its
startup values and its Save writes them back over the first screen's change.
"""
import os
import sys
from unittest.mock import MagicMock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt6")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from types import SimpleNamespace

from PyQt6.QtWidgets import QApplication, QMessageBox, QWidget


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def screens(app, monkeypatch):
    """A Pro and a Simple Settings screen over one in-memory config section."""
    import settings_tab
    import simple_mode
    import simple_settings_tab
    import ui_config

    state = {"settings": {}}
    monkeypatch.setattr(ui_config, "load_section",
                        lambda section: dict(state.get(section, {})))
    monkeypatch.setattr(ui_config, "update_section",
                        lambda section, values: state.setdefault(section, {}).update(values))
    monkeypatch.setattr(simple_mode, "load_simple_mode", lambda: True)
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))

    pro = settings_tab.SettingsTab(gl=None)
    simple = simple_settings_tab.SimpleSettingsTab(None)
    return SimpleNamespace(state=state, pro=pro, simple=simple)


def test_a_choice_saved_in_simple_mode_is_shown_in_pro_mode(screens):
    screens.simple.auto_lock_check.setChecked(False)
    screens.simple._save_settings()
    assert screens.state["settings"]["auto_lock"] is False

    screens.pro.refresh()
    assert screens.pro.auto_lock_check.isChecked() is False


def test_a_choice_saved_in_pro_mode_is_shown_in_simple_mode(screens):
    screens.pro.auto_lock_check.setChecked(False)
    screens.pro._save_settings()
    assert screens.state["settings"]["auto_lock"] is False

    screens.simple.refresh()
    assert screens.simple.auto_lock_check.isChecked() is False


def test_the_new_auto_lock_option_travels_between_modes(screens):
    screens.simple.auto_lock_passphrase_check.setChecked(False)
    screens.simple._save_settings()

    screens.pro.refresh()
    assert screens.pro.auto_lock_passphrase_check.isChecked() is False

    screens.pro.auto_lock_passphrase_check.setChecked(True)
    screens.pro._save_settings()

    screens.simple.refresh()
    assert screens.simple.auto_lock_passphrase_check.isChecked() is True


def test_entering_pro_settings_reloads_the_shared_section(app):
    """The tab refresh map must include the Pro Settings screen."""
    from ui_main import BudgetApp

    class Page(QWidget):
        def __init__(self):
            super().__init__()
            self.refreshed = 0

        def refresh(self):
            self.refreshed += 1

    page = Page()
    names = [
        "tab_overview", "tab_accounts", "tab_transactions", "tab_transactions2",
        "tab_investments", "tab_budgets", "tab_recurring", "tab_charts",
        "tab_reports", "tab_reconcile", "tab_rules", "tab_balance", "tab_taxes",
        "tab_audit", "tab_simple_home", "tab_simple_money", "tab_simple_plans",
        "tab_simple_reports", "tab_simple_sync", "tab_simple_investments",
        "tab_simple_taxes", "tab_simple_settings",
    ]
    attrs = {name: MagicMock() for name in names}
    attrs["tab_settings"] = page
    attrs["refresh_overview"] = MagicMock()
    attrs["refresh_accounts_table"] = MagicMock()
    attrs["refresh_balance_sheet"] = MagicMock()
    fake = SimpleNamespace(**attrs)
    fake.stacked_widget = SimpleNamespace(widget=lambda _i: page)

    BudgetApp._refresh_current_tab(fake, 0)

    assert page.refreshed == 1, \
        "showing Pro Settings must re-read the section Simple Mode saved"
