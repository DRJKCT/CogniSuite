"""
test_ledger_rebind.py -- a constructed Pro tab follows the ledger it is pointed at.

The onboarding tour swaps a tab's ledger reference for the practice ledger. The
InvestmentEngine, CryptoEngine and TaxProfileManager are built once in their
constructors and keep whichever ledger they were built with; the tab's refresh
path has to notice the change and rebuild them. These tests do exactly what the
swap does -- point a constructed tab at a second ledger, then call its refresh
path -- and assert the engines followed.
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt6")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6.QtWidgets import QApplication

from ledger import GeneralLedger

DEK = "ab" * 32


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _two_ledgers(tmp_path):
    real = GeneralLedger(str(tmp_path / "real.db"), DEK)
    practice = GeneralLedger(str(tmp_path / "practice.db"), DEK)
    assert real.set_base_currency("CAD")[0]
    assert practice.set_base_currency("CAD")[0]
    return real, practice


def test_the_investments_tab_rebinds_both_engines(app, tmp_path):
    from investments_tab import InvestmentsAndCryptoTab

    real, practice = _two_ledgers(tmp_path)
    tab = InvestmentsAndCryptoTab(real)
    tab.gl = practice
    tab.investments_subtab.gl = practice
    tab.crypto_subtab.gl = practice

    tab.refresh_all()

    assert tab.investments_subtab.engine.gl is practice
    assert tab.crypto_subtab.engine.gl is practice


def test_the_tax_tab_rebinds_its_profile_manager(app, tmp_path):
    from tax_tab import TaxTab

    real, practice = _two_ledgers(tmp_path)
    tab = TaxTab(real)
    tab.gl = practice

    tab.refresh_summary()

    assert tab.profile_manager.gl is practice


def test_the_investments_tab_returns_to_the_real_ledger(app, tmp_path):
    """The swap calls refresh() on the way in and on the way out."""
    from investments_tab import InvestmentsAndCryptoTab

    real, practice = _two_ledgers(tmp_path)
    tab = InvestmentsAndCryptoTab(real)

    tab.gl = practice
    tab.investments_subtab.gl = practice
    tab.crypto_subtab.gl = practice
    tab.refresh()
    assert tab.investments_subtab.engine.gl is practice

    tab.gl = real
    tab.investments_subtab.gl = real
    tab.crypto_subtab.gl = real
    tab.refresh()
    assert tab.investments_subtab.engine.gl is real
    assert tab.crypto_subtab.engine.gl is real


def test_the_tax_tab_returns_to_the_real_ledger(app, tmp_path):
    from tax_tab import TaxTab

    real, practice = _two_ledgers(tmp_path)
    tab = TaxTab(real)

    tab.gl = practice
    tab.refresh()
    assert tab.profile_manager.gl is practice

    tab.gl = real
    tab.refresh()
    assert tab.profile_manager.gl is real
