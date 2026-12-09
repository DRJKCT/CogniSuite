"""
test_tour_entry.py -- the Settings entry points for the tours.

The welcome screen offers the tour once; after that, Settings is the only
way back in. Both buttons must ask for the right tour, and the Pro tour
must be visibly still to come.
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt6")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6.QtWidgets import QApplication

from ledger import GeneralLedger

DEK = "12" * 32


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def test_settings_asks_for_each_tour_and_says_the_pro_one_is_wip(app, tmp_path):
    from simple_settings_tab import SimpleSettingsTab

    gl = GeneralLedger(str(tmp_path / "settings.db"), DEK)
    tab = SimpleSettingsTab(gl, gl=gl)

    asked = []
    tab.tour_requested.connect(asked.append)
    tab.tour_core_button.click()
    tab.tour_full_button.click()

    assert asked == ["core", "full"]
    assert "work in progress" in tab.tour_pro_label.text().lower()

    onboarding = []
    tab.onboarding_test_requested.connect(lambda: onboarding.append(True))
    tab.onboarding_test_button.click()
    assert onboarding == [True]
    assert "temporary" in tab.onboarding_test_button.text().lower()


def test_pro_settings_has_a_temporary_onboarding_test_button(app):
    from settings_tab import SettingsTab

    tab = SettingsTab(gl=None)
    asked = []
    tab.onboarding_test_requested.connect(lambda: asked.append(True))

    tab.onboarding_test_button.click()

    assert asked == [True]
    assert "temporary" in tab.onboarding_test_button.text().lower()


def test_the_welcome_dialog_asks_for_a_mode_and_tutorial(app):
    from welcome import WelcomeDialog

    dialog = WelcomeDialog()
    assert dialog.mode_chosen is None
    assert dialog.take_tutorial is False
    dialog._take_tutorial()
    assert dialog.mode_chosen is True
    assert dialog.take_tutorial is True
