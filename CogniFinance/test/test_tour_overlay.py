"""
test_tour_overlay.py -- the spotlight geometry and the overlay widget.

The overlay is four panes around a cutout (so the highlighted control
stays clickable) plus a bubble. The pane math is pure; the widget test
checks the panes are placed exactly where that math says, and that the
bubble never leaves the window.
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt6")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PyQt6.QtCore import QRect
from PyQt6.QtWidgets import QApplication, QWidget

import tour_overlay as O


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def area(rect):
    return max(0, rect.width()) * max(0, rect.height())


# -------------------------------------------------------------- pane math ---

def test_center_cutout_leaves_four_panes_and_no_gap():
    bounds = QRect(0, 0, 1000, 700)
    cutout = QRect(200, 150, 300, 120)

    top, bottom, left, right = O.split_around(cutout, bounds)

    assert area(top) + area(bottom) + area(left) + area(right) == (
        area(bounds) - area(cutout))
    # Nothing overlaps the cutout.
    for pane in (top, bottom, left, right):
        assert not pane.intersects(cutout)


def test_cutout_in_the_corner_collapses_two_panes():
    bounds = QRect(0, 0, 1000, 700)
    top, bottom, left, right = O.split_around(QRect(0, 0, 200, 80), bounds)

    assert area(top) == 0
    assert area(left) == 0
    assert area(bottom) > 0 and area(right) > 0


def test_a_cutout_larger_than_the_window_is_clamped():
    bounds = QRect(0, 0, 800, 600)
    top, bottom, left, right = O.split_around(QRect(-50, -50, 5000, 5000), bounds)

    assert area(top) + area(bottom) + area(left) + area(right) == 0


def test_the_panes_cover_the_window_minus_the_cutout_for_odd_offsets():
    bounds = QRect(0, 0, 641, 483)
    cutout = QRect(37, 29, 101, 53)
    panes = O.split_around(cutout, bounds)

    assert sum(area(p) for p in panes) == area(bounds) - area(cutout)
    for pane in panes:
        assert not pane.intersects(cutout)


def test_the_bubble_sits_below_the_cutout_when_there_is_room():
    bounds = QRect(0, 0, 1000, 700)
    cutout = QRect(300, 100, 200, 60)
    bubble = O.bubble_rect(cutout, bounds, 320, 140)

    assert bubble.top() >= cutout.bottom()
    assert bubble.intersects(bounds)


def test_the_bubble_flips_above_when_the_cutout_is_near_the_bottom():
    bounds = QRect(0, 0, 1000, 700)
    cutout = QRect(300, 620, 200, 60)
    bubble = O.bubble_rect(cutout, bounds, 320, 140)

    assert bubble.bottom() <= cutout.top()


def test_the_bubble_is_clamped_inside_the_window():
    bounds = QRect(0, 0, 1000, 700)
    cutout = QRect(900, 300, 90, 40)
    bubble = O.bubble_rect(cutout, bounds, 360, 150)

    assert bounds.contains(bubble)


# ------------------------------------------------------------ the widget ---

def test_the_widget_places_its_panes_on_the_cutout(app):
    parent = QWidget()
    parent.resize(1000, 700)
    overlay = O.TourOverlay(parent)
    cutout = QRect(200, 150, 300, 120)

    overlay.show_step(title="Quick add", body="Add a coffee.",
                      counter="Step 2 of 12", cutout=cutout)
    overlay.sync_geometry()

    for pane, expected in zip(overlay.panes, O.split_around(cutout, parent.rect())):
        assert pane.geometry() == expected

    assert parent.rect().contains(overlay.bubble.geometry())


def test_next_and_exit_buttons_emit_their_signals(app):
    parent = QWidget()
    parent.resize(1000, 700)
    overlay = O.TourOverlay(parent)
    overlay.show_step(title="T", body="B", counter="Step 1 of 12",
                      cutout=QRect(100, 100, 50, 50))

    got = []
    overlay.next_requested.connect(lambda: got.append("next"))
    overlay.exit_requested.connect(lambda: got.append("exit"))
    overlay._next_button.click()
    overlay._exit_button.click()
    assert got == ["next", "exit"]


def test_the_dismiss_button_sits_in_the_header(app):
    parent = QWidget()
    parent.resize(1000, 700)
    overlay = O.TourOverlay(parent)
    overlay.show_step(title="T", body="B", counter="Step 1 of 12",
                      cutout=QRect(100, 100, 50, 50))

    assert overlay._exit_button.parentWidget() is overlay._header
    assert overlay._next_button.parentWidget() is not overlay._header


def test_hiding_the_overlay_hides_every_piece(app):
    parent = QWidget()
    parent.resize(1000, 700)
    overlay = O.TourOverlay(parent)
    overlay.show_step(title="T", body="B", counter="Step 1 of 12",
                      cutout=QRect(100, 100, 50, 50))
    overlay.hide_overlay()

    assert not overlay.bubble.isVisible()
    assert all(not pane.isVisible() for pane in overlay.panes)


def test_the_bubble_follows_the_app_theme(app):
    parent = QWidget()
    overlay = O.TourOverlay(parent)

    overlay.set_dark(True)
    assert overlay.bubble.styleSheet() == O._BUBBLE_STYLE_DARK

    overlay.set_dark(False)
    assert overlay.bubble.styleSheet() == O._BUBBLE_STYLE_LIGHT

