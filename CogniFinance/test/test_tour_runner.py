"""
test_tour_runner.py -- the runner connects a step's widget to the overlay.

The engine decides which step; the overlay draws it. The runner is the
piece that says "wait for this action", moves on when it happens, and
remembers where the person stopped.
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt6")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6.QtWidgets import QApplication, QLineEdit, QPushButton, QWidget

import tour_engine as E
import tour_overlay as O
from tour_runner import TourRunner


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


class Host(QWidget):
    def __init__(self):
        super().__init__()
        self.resize(900, 600)
        self.button = QPushButton("Add", self)
        self.button.setGeometry(40, 40, 120, 40)
        self.line = QLineEdit(self)
        self.line.setGeometry(40, 120, 200, 32)
        self.navigated = []

    def navigate_for_tour(self, screen):
        self.navigated.append(screen)


def make_beat_tour():
    def wrong(app):
        text = app.line.text().strip().lower()
        if text in ("", "o", "ok"):
            return ""
        return "Type ok"

    return E.Tour("b", "beats", (
        E.Step(id="guided", title="Guided", body="Type ok", screen="Somewhere",
               beats=(
                   E.Beat(prompt="Type ok", target=lambda app: app.line,
                          poll=lambda app: app.line.text().strip().lower() == "ok",
                          warning=wrong),
                   E.Beat(prompt="Second", target=lambda app: app.button),
                   E.Beat(prompt="Third", target=lambda app: app.button),
               )),
        E.Step(id="fin", title="Done", body="Done", is_finale=True),
    ))


def make_tour():
    return E.Tour("t", "test tour", (
        E.Step(id="s1", title="One", body="Press Add", screen="Somewhere",
               target=lambda app: app.button,
               signal=(lambda app: app.button, "clicked")),
        E.Step(id="s2", title="Two", body="Done", next_label="Done",
               is_finale=True),
    ))


@pytest.fixture
def runner(qapp):
    host = Host()
    host.show()
    qapp.processEvents()
    store = E.MemoryProgress()
    overlay = O.TourOverlay(host)
    tour_runner = TourRunner(host, overlay, store, {"t": make_tour()})
    try:
        yield host, tour_runner, store, overlay
    finally:
        overlay.hide_overlay()
        host.deleteLater()


def test_the_step_waits_for_its_action_then_moves_on(qapp, runner):
    host, run, store, overlay = runner
    done = []
    run.finished.connect(done.append)
    run.start("t")

    assert overlay.visible is True
    assert run.state.step.id == "s1"
    assert host.navigated == ["Somewhere"]

    # Nothing happens until the real action fires.
    qapp.processEvents()
    assert run.state.step.id == "s1"

    host.button.click()
    qapp.processEvents()
    assert run.state.step.id == "s2"


def test_the_finale_finishes_and_marks_the_tour_complete(qapp, runner):
    host, run, store, overlay = runner
    done = []
    run.finished.connect(done.append)
    run.start("t")
    host.button.click()
    qapp.processEvents()

    run.next()
    assert done == ["t"]
    assert store.load()["t_completed"] is True
    assert overlay.visible is False


def test_exiting_mid_tour_remembers_the_step(qapp, runner):
    host, run, store, overlay = runner
    exited = []
    run.exited.connect(exited.append)
    run.start("t")
    run.exit_tour()

    assert exited == ["t"]
    assert overlay.visible is False
    assert E.resume_step(store.load(), "t") == "s1"


def test_skip_advances_without_performing_the_action(qapp, runner):
    host, run, store, overlay = runner
    run.start("t")
    run.skip()
    qapp.processEvents()
    assert run.state.step.id == "s2"


def test_back_returns_to_the_previous_step(qapp, runner):
    host, run, store, overlay = runner
    run.start("t")
    host.button.click()
    qapp.processEvents()
    assert run.state.step.id == "s2"

    run.back()
    assert run.state.step.id == "s1"


def test_next_moves_one_beat_not_the_whole_step(qapp, runner):
    host, run, store, overlay = runner
    beat_tour = make_beat_tour()
    run._tours["b"] = beat_tour
    run.start("b")

    assert run.beat_index == 0
    host.line.setText("ok")
    run.next()
    assert run.beat_index == 1
    assert run.state.step.id == "guided"
    run.next()
    assert run.beat_index == 2
    run.next()
    assert run.state.step.id == "fin"


def test_a_wrong_value_warns_and_does_not_advance(qapp, runner):
    host, run, store, overlay = runner
    run._tours["b"] = make_beat_tour()
    run.start("b")

    host.line.setText("wrong")
    run._poll_check()
    assert run.beat_index == 0
    assert "type ok" in overlay._hint.text().lower()

    host.line.setText("ok")
    run._poll_check()
    assert run.beat_index == 1


def test_a_value_that_is_ok_on_entry_waits_for_a_change(qapp, runner):
    host, run, store, overlay = runner
    run._tours["b"] = make_beat_tour()
    host.line.setText("ok")
    run.start("b")

    run._poll_check()
    assert run.beat_index == 0      # already true on entry: do not jump

    run.next()
    run.back()
    run._poll_check()
    assert run.beat_index == 0      # back must not bounce forward


def test_next_cannot_bypass_a_gated_beat(qapp, runner):
    host, run, store, overlay = runner
    run._tours["b"] = make_beat_tour()
    run.start("b")

    host.line.setText("wrong")
    run.next()
    assert run.beat_index == 0
    assert "type ok" in overlay._hint.text().lower()

    host.line.setText("ok")
    run.next()
    assert run.beat_index == 1


def test_next_cannot_bypass_an_action_beat(qapp, runner):
    """The Add beat waits for the real action. Next must not skip it."""
    host, run, store, overlay = runner
    run.start("t")
    assert run.state.step.id == "s1"

    run.next()
    assert run.state.step.id == "s1"      # still waiting for the click
    assert overlay._hint.text()


def test_next_cannot_bypass_a_polled_action_beat(qapp, runner):
    """A beat that waits on a polled check (Sync Log) must not be skipped."""
    host, run, store, overlay = runner
    tour = E.Tour("p", "poll", (
        E.Step(id="p1", title="P", body="Expand", screen=None,
               beats=(E.Beat(prompt="Expand", target=lambda app: app.button,
                             poll=lambda app: False),)),
        E.Step(id="p2", title="F", body="F", is_finale=True)))
    run._tours["p"] = tour
    run.start("p")

    run.next()
    assert run.state.step.id == "p1"


def test_a_failed_action_check_warns_and_stays(qapp, runner):
    """Add posts something, but not what the tour taught: stay and explain."""
    host, run, store, overlay = runner
    tour = E.Tour("a", "act", (
        E.Step(id="a1", title="A", body="Click", screen=None,
               beats=(E.Beat(prompt="Click", target=lambda app: app.button,
                             signal=(lambda app: app.button, "clicked"),
                             check=lambda app: getattr(app, "ok", False),
                             warning=lambda app: "not right"),)),
        E.Step(id="a2", title="F", body="F", is_finale=True)))
    run._tours["a"] = tour
    host.ok = False
    run.start("a")

    host.button.click()
    assert run.state.step.id == "a1"
    assert "not right" in overlay._hint.text().lower()

    host.ok = True
    host.button.click()
    assert run.state.step.id == "a2"


def test_skip_still_abandons_the_whole_step(qapp, runner):
    host, run, store, overlay = runner
    run._tours["b"] = make_beat_tour()
    run.start("b")

    run.skip()
    assert run.state.step.id == "fin"


def test_escape_works_from_inside_a_field(qapp, runner):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest

    host, run, store, overlay = runner
    run._tours["b"] = make_beat_tour()
    exited = []
    run.exited.connect(exited.append)
    run.start("b")

    host.line.setFocus()
    QTest.keyClick(host.line, Qt.Key.Key_Escape)
    assert exited == ["b"]


def test_a_modal_dialog_suspends_and_resumes_the_tour(qapp, runner):
    """Assign money and the transaction editor open modal dialogs. The tour
    must step out of their way and come back when they close."""
    from PyQt6.QtWidgets import QDialog

    host, run, store, overlay = runner
    run.start("t")
    dialog = QDialog(host)
    dialog.setModal(True)
    dialog.show()
    qapp.processEvents()
    assert QApplication.activeModalWidget() is dialog

    run._watch_modals()
    assert overlay.visible is True          # still the runner's current step
    assert overlay.bubble.isVisible() is False

    dialog.close()
    qapp.processEvents()
    run._watch_modals()
    assert overlay.bubble.isVisible() is True
