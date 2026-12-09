"""
test_tour_steps.py -- every step points at a real widget.

The tour's copy is allowed to change freely; what must not happen is a
step pointing at a widget that was renamed or moved. This builds the
seven Simple screens for real and resolves every target.
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt6")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime
from types import SimpleNamespace

from PyQt6.QtWidgets import QApplication, QWidget

from ledger import GeneralLedger
import tour_engine as E
import tour_steps

DEK = "ef" * 32
SCREENS = {"Simple Home", "Simple Money", "Plans", "Simple Reports",
           "Simple Investments", "Simple Taxes", "Simple Sync"}


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(scope="module")
def fake_app(app, tmp_path_factory):
    path = tmp_path_factory.mktemp("steps") / "ledger.db"
    gl = GeneralLedger(str(path), DEK)
    assert gl.set_base_currency("CAD")[0]

    from simple_home_tab import SimpleHomeTab
    from simple_investments_tab import SimpleInvestmentsTab
    from simple_money_tab import SimpleMoneyTab
    from simple_plans_tab import SimplePlansTab
    from simple_reports_tab import SimpleReportsTab
    from simple_sync_tab import SimpleSyncTab
    from simple_tax_tab import SimpleTaxTab

    now = lambda: datetime(2026, 11, 15, 9, 0)  # noqa: E731
    return SimpleNamespace(
        tab_simple_home=SimpleHomeTab(gl, now_fn=now),
        tab_simple_money=SimpleMoneyTab(
            gl, now_fn=now, import_actions={"Import CSV\u2026": lambda: None}),
        tab_simple_plans=SimplePlansTab(gl, now_fn=now),
        tab_simple_reports=SimpleReportsTab(gl, now_fn=now),
        tab_simple_investments=SimpleInvestmentsTab(gl),
        tab_simple_taxes=SimpleTaxTab(gl),
        tab_simple_sync=SimpleSyncTab(gl),
        _navigate_to_target=lambda target: None,
    )


def test_the_core_tour_is_twelve_steps_covering_every_screen(fake_app):
    core = tour_steps.TOURS[E.TOUR_CORE]
    assert len(core.steps) == 12
    screens = {step.screen for step in core.steps if step.screen}
    assert screens == SCREENS


def test_step_ids_are_unique_and_the_finale_comes_last(fake_app):
    for tour in tour_steps.TOURS.values():
        ids = [step.id for step in tour.steps]
        assert len(ids) == len(set(ids)), f"duplicate step id in {tour.id}"
        assert tour.steps[-1].is_finale
        assert tour.steps[-1].target is None
        assert sum(1 for step in tour.steps if step.is_finale) == 1


def test_every_step_has_copy_and_a_known_screen(fake_app):
    for tour in tour_steps.TOURS.values():
        for step in tour.steps:
            assert step.title.strip()
            assert step.body.strip()
            assert step.screen is None or step.screen in SCREENS


def test_every_target_resolves_to_a_visible_capable_widget(fake_app):
    for tour in tour_steps.TOURS.values():
        for step in tour.steps:
            if step.target is None:
                continue
            widget = step.target(fake_app)
            assert isinstance(widget, QWidget), f"{step.id} target is not a widget"
            assert step.screen is not None, f"{step.id} points somewhere with no screen"


def test_the_add_step_is_guided_and_every_beat_resolves(fake_app):
    step = next(step for step in tour_steps.CORE_STEPS if step.id == "home.add")
    assert len(step.beats) == 6
    for beat in step.beats:
        if beat.target is not None:
            assert isinstance(beat.target(fake_app), QWidget), \
                f"beat {beat.prompt!r} does not resolve"


def test_the_account_beat_is_gated_not_just_a_next(fake_app):
    """Next must not pass this beat while the form says another account."""
    step = next(step for step in tour_steps.CORE_STEPS if step.id == "home.add")
    account = step.beats[3]
    assert account.poll is not None and account.warning is not None
    assert isinstance(account.poll(fake_app), bool)


def test_the_import_step_names_ofx_and_qfx():
    """The step said only 'bank files'; a user needs the format named.

    The full tour teaches the import card, so it is where a first-time user
    learns which download the app wants. OFX and QFX must be named, and the
    PDF/CSV alternatives offered, so the instruction is actionable.
    """
    step = next(step for step in tour_steps.FULL_STEPS if step.id == "money.import")
    body = step.body.lower()
    assert "ofx" in body and "qfx" in body, step.body
    assert "pdf" in body and "csv" in body, step.body
    assert "statement" in body, step.body


def test_navigation_screens_are_the_ones_the_sidebar_knows(fake_app):
    import shell_config
    known = set(shell_config.targets(simple=True, show_advanced=False))
    for tour in tour_steps.TOURS.values():
        for step in tour.steps:
            if step.screen:
                assert step.screen in known, f"{step.id} navigates to unknown screen"
