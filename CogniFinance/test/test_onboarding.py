"""
test_onboarding.py -- the first-run mode choice and tutorial offer.

The dialog is pure presentation. The coordinator is what applies the mode,
marks the offer and starts the matching tutorial. Both are exercised here
without a real BudgetApp or a real ledger.
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt6")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6.QtWidgets import QApplication, QLabel

import tour_engine as E
import welcome


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


# ------------------------------------------------------------------- dialog
def test_dialog_defaults_to_simple_and_offers_the_core_tour(app):
    dialog = welcome.WelcomeDialog()

    assert dialog.simple_radio.isChecked() is True
    assert dialog.pro_radio.isChecked() is False
    assert dialog.mode_chosen is None
    assert dialog.take_tutorial is False
    assert dialog.tutorial_button.text() == "Take the 2-minute tour"
    assert "practice data" in dialog.tutorial_note.text().lower()


def test_choosing_pro_updates_the_offer(app):
    dialog = welcome.WelcomeDialog()

    dialog.pro_radio.setChecked(True)

    assert dialog.simple_radio.isChecked() is False
    assert dialog.tutorial_button.text() == "Open Pro tutorials"
    assert "one at a time" in dialog.tutorial_note.text().lower()


def test_taking_the_tutorial_records_the_mode(app):
    simple = welcome.WelcomeDialog()
    simple._take_tutorial()
    assert simple.mode_chosen is True
    assert simple.take_tutorial is True

    pro = welcome.WelcomeDialog()
    pro.pro_radio.setChecked(True)
    pro._take_tutorial()
    assert pro.mode_chosen is False
    assert pro.take_tutorial is True


def test_exploring_records_the_mode_without_the_tutorial(app):
    dialog = welcome.WelcomeDialog()
    dialog.pro_radio.setChecked(True)

    dialog._explore()

    assert dialog.mode_chosen is False
    assert dialog.take_tutorial is False


def test_closing_leaves_the_mode_unchosen(app):
    dialog = welcome.WelcomeDialog()
    dialog.simple_radio.setChecked(True)

    dialog.reject()

    assert dialog.mode_chosen is None
    assert dialog.take_tutorial is False


def test_dialog_fits_its_content(app):
    dialog = welcome.WelcomeDialog()
    dialog.adjustSize()

    assert dialog.minimumWidth() >= 560
    assert dialog.footer_label.wordWrap() is True

    content = dialog.width() - 48
    for label in dialog.findChildren(QLabel):
        if not label.wordWrap():
            assert label.sizeHint().width() <= content, (
                f"{label.text()!r} does not fit the dialog")
    assert (dialog.tutorial_button.sizeHint().width()
            + dialog.explore_button.sizeHint().width()) <= content


# --------------------------------------------------------------- coordinator
class FakeWindow:
    def __init__(self):
        self.calls = []

    def _apply_simple_mode(self, simple, persist=True):
        self.calls.append(("mode", bool(simple), bool(persist)))

    def start_tour(self, tour_id):
        self.calls.append(("tour", tour_id))

    def open_pro_tutorials(self):
        self.calls.append(("pro_tutorials",))


def _offer(mode_chosen, take_tutorial, store=None, force=False):
    window = FakeWindow()
    shown = []

    class FakeDialog:
        def __init__(self, parent=None):
            shown.append(parent)
            self.mode_chosen = mode_chosen
            self.take_tutorial = take_tutorial

        def exec(self):
            return 0

    store = store if store is not None else E.MemoryProgress()
    result = welcome.offer_onboarding(
        window, store=store, dialog_factory=FakeDialog, force=force)
    return result, window, store, shown


def test_simple_choice_persists_mode_then_starts_the_core_tour():
    result, window, store, shown = _offer(True, True)

    assert result is True
    assert window.calls == [("mode", True, True), ("tour", "core")]
    assert E.should_offer(store.load()) is False
    assert len(shown) == 1


def test_pro_choice_persists_mode_then_opens_pro_tutorials():
    result, window, store, _shown = _offer(False, True)

    assert result is False
    assert window.calls == [("mode", False, True), ("pro_tutorials",)]
    assert E.should_offer(store.load()) is False


def test_exploring_applies_the_mode_without_a_tutorial():
    result, window, store, _shown = _offer(True, False)

    assert result is True
    assert window.calls == [("mode", True, True)]
    assert E.should_offer(store.load()) is False


def test_closing_changes_no_mode_and_starts_no_tutorial():
    result, window, store, _shown = _offer(None, False)

    assert result is None
    assert window.calls == []
    assert E.should_offer(store.load()) is False


def test_force_shows_the_offer_after_it_was_already_made():
    store = E.MemoryProgress({"offered": True})

    result, window, store, shown = _offer(True, True, store=store, force=True)

    assert result is True
    assert len(shown) == 1
    assert window.calls == [("mode", True, True), ("tour", "core")]
    assert E.should_offer(store.load()) is False


def test_the_offer_is_never_shown_twice():
    _result, _window, store, shown = _offer(True, True)
    assert len(shown) == 1

    def fail_factory(parent=None):
        raise AssertionError("the onboarding dialog must not be shown again")

    again = welcome.offer_onboarding(
        FakeWindow(), store=store, dialog_factory=fail_factory)
    assert again is None


def test_a_failed_offer_record_does_not_block_the_tutorial():
    class FailingStore(E.MemoryProgress):
        def save(self, progress):
            raise OSError("disk full")

    result, window, _store, _shown = _offer(
        True, True, store=FailingStore())

    assert result is True
    assert window.calls == [("mode", True, True), ("tour", "core")]


# --------------------------------------------------------------- main wiring
def test_budget_app_test_entry_forces_the_offer(monkeypatch):
    import ui_main

    calls = []
    monkeypatch.setattr(
        welcome, "offer_onboarding",
        lambda window, force=False: calls.append((window, force)))

    class Fake:
        _tour_parts = None

    fake = Fake()
    ui_main.BudgetApp.open_onboarding_test(fake)
    assert calls == [(fake, True)]


def test_budget_app_test_entry_is_a_no_op_during_a_tour(monkeypatch):
    import ui_main

    calls = []
    monkeypatch.setattr(
        welcome, "offer_onboarding",
        lambda window, force=False: calls.append(window))

    class Fake:
        _tour_parts = object()

    ui_main.BudgetApp.open_onboarding_test(Fake())
    assert calls == []


def test_main_delegates_and_swallows_onboarding_errors(monkeypatch):
    import main

    calls = []
    monkeypatch.setattr(
        welcome, "offer_onboarding",
        lambda window: calls.append(window) or True)
    parent = object()
    main._offer_welcome(parent)
    assert calls == [parent]

    def boom(window):
        raise RuntimeError("boom")

    monkeypatch.setattr(welcome, "offer_onboarding", boom)
    main._offer_welcome(object())  # a welcome failure must not stop startup
