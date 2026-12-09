"""
tour_overlay.py ver 0.1
For CogniFinance ver 0.9.73

The visual layer of the onboarding tour: a dimmed screen with a hole cut
around the control being taught, and a bubble beside it.

WHY FOUR PANES
==============
A single full-screen overlay would swallow every click, including the one
the step is asking for. Four panes around a cutout leave the target
clickable, so the person performs the real action on the real widget.

The bubble is a plain frame; the tour's engine decides what it says and
when to move on (tour_runner.py). This module only knows geometry,
paint and the four buttons.
"""
import logging
from typing import Callable, Optional, Tuple

from PyQt6.QtCore import QObject, QRect, QTimer, Qt, pyqtSignal
from PyQt6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QPushButton,
                             QVBoxLayout, QWidget)

logger = logging.getLogger(__name__)

_PANE_STYLE = "background: rgba(15, 23, 42, 0.55);"
_BUBBLE_STYLE_DARK = """
QFrame#TourBubble {
    background: #0f172a;
    border: 1px solid #334155;
    border-radius: 10px;
}
QFrame#TourBubble QWidget {
    background: transparent;
}
QFrame#TourBubble QLabel {
    color: #e2e8f0;
    background: transparent;
}
QFrame#TourBubble QLabel#TourTitle {
    color: #ffffff;
    font-size: 15px;
    font-weight: 700;
}
QFrame#TourBubble QLabel#TourCounter {
    color: #94a3b8;
    font-size: 11px;
}
QFrame#TourBubble QLabel#TourHint {
    color: #fbbf24;
    font-size: 12px;
}
QFrame#TourBubble QPushButton {
    background: #1e293b;
    color: #e2e8f0;
    border: 1px solid #334155;
    border-radius: 6px;
    padding: 6px 12px;
}
QFrame#TourBubble QPushButton#TourNext {
    background: #0d9488;
    color: #ffffff;
    border: none;
}
QFrame#TourBubble QPushButton#TourExit {
    border: none;
    color: #94a3b8;
    padding: 6px 8px;
}
"""

_BUBBLE_STYLE_LIGHT = """
QFrame#TourBubble {
    background: #ffffff;
    border: 1px solid #cbd5e1;
    border-radius: 10px;
}
QFrame#TourBubble QWidget {
    background: transparent;
}
QFrame#TourBubble QLabel {
    color: #0f172a;
    background: transparent;
}
QFrame#TourBubble QLabel#TourTitle {
    color: #0f172a;
    font-size: 15px;
    font-weight: 700;
}
QFrame#TourBubble QLabel#TourCounter {
    color: #64748b;
    font-size: 11px;
}
QFrame#TourBubble QLabel#TourHint {
    color: #b45309;
    font-size: 12px;
}
QFrame#TourBubble QPushButton {
    background: #f1f5f9;
    color: #0f172a;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 6px 12px;
}
QFrame#TourBubble QPushButton#TourNext {
    background: #0d9488;
    color: #ffffff;
    border: none;
}
QFrame#TourBubble QPushButton#TourExit {
    border: none;
    color: #64748b;
    padding: 6px 8px;
}
"""

_MARGIN = 12
_BUBBLE_WIDTH = 380
_ARROW = 14


class _Pointer(QWidget):
    """A small triangle on the bubble edge, pointing at the highlighted control."""

    def __init__(self, parent):
        super().__init__(parent)
        self._direction = "up"
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.hide()

    def set_direction(self, direction: str) -> None:
        self._direction = direction
        self.update()

    def paintEvent(self, _event):
        from PyQt6.QtCore import QPoint
        from PyQt6.QtGui import QColor, QPainter, QPolygon

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(QColor("#0f172a"))
        painter.setPen(Qt.PenStyle.NoPen)
        w, h = self.width(), self.height()
        points = {
            "up": [QPoint(w // 2, 0), QPoint(0, h), QPoint(w, h)],
            "down": [QPoint(w // 2, h), QPoint(0, 0), QPoint(w, 0)],
            "left": [QPoint(0, h // 2), QPoint(w, 0), QPoint(w, h)],
            "right": [QPoint(w, h // 2), QPoint(0, 0), QPoint(0, h)],
        }[self._direction]
        painter.drawPolygon(QPolygon(points))


# ------------------------------------------------------------------ geometry
def split_around(cutout: QRect, bounds: QRect) -> Tuple[QRect, QRect, QRect, QRect]:
    """The four panes covering ``bounds`` except ``cutout``.

    Returned in the order (top, bottom, left, right). The cutout is
    clamped to the bounds first, so a widget hanging off the window edge
    cannot leave an unpainted strip.
    """
    cut = cutout.intersected(bounds) if cutout.isValid() else QRect()
    if cut.isEmpty():
        return (QRect(bounds), QRect(), QRect(), QRect())
    top = QRect(bounds.left(), bounds.top(),
                bounds.width(), cut.top() - bounds.top())
    bottom = QRect(bounds.left(), cut.bottom() + 1,
                   bounds.width(), bounds.bottom() - cut.bottom())
    left = QRect(bounds.left(), cut.top(),
                 cut.left() - bounds.left(), cut.height())
    right = QRect(cut.right() + 1, cut.top(),
                  bounds.right() - cut.right(), cut.height())
    return (top, bottom, left, right)


def _clamp(value: int, low: int, high: int) -> int:
    if high < low:
        return low
    return max(low, min(value, high))


def bubble_rect(cutout: QRect, bounds: QRect, width: int, height: int) -> QRect:
    """Where the bubble goes: below the cutout, above it, beside it, clamped.

    An empty cutout (a centred card, e.g. the tour's finale) centres the
    bubble in the window.
    """
    if not cutout.isValid() or cutout.isEmpty():
        return QRect(bounds.center().x() - width // 2,
                     bounds.center().y() - height // 2,
                     width, height).intersected(
                         bounds.adjusted(_MARGIN, _MARGIN, -_MARGIN, -_MARGIN))

    max_x = bounds.right() - width + 1 - _MARGIN
    x = _clamp(cutout.center().x() - width // 2, bounds.left() + _MARGIN, max_x)

    below = cutout.bottom() + 1 + _MARGIN
    if below + height <= bounds.bottom() - _MARGIN:
        y = below
    else:
        above = cutout.top() - _MARGIN - height
        if above >= bounds.top() + _MARGIN:
            y = above
        else:
            y = _clamp(cutout.center().y() - height // 2,
                       bounds.top() + _MARGIN,
                       bounds.bottom() - height + 1 - _MARGIN)
            if cutout.center().x() < bounds.center().x():
                x = _clamp(cutout.right() + 1 + _MARGIN,
                           bounds.left() + _MARGIN, max_x)
            else:
                x = _clamp(cutout.left() - _MARGIN - width,
                           bounds.left() + _MARGIN, max_x)
    return QRect(x, y, width, height)


# --------------------------------------------------------------------- panes
def _make_pane(parent: QWidget) -> QFrame:
    pane = QFrame(parent)
    pane.setStyleSheet(_PANE_STYLE)
    pane.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
    pane.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    pane.hide()
    return pane


class TourOverlay(QObject):
    """Owns the panes and the bubble for one main window."""

    next_requested = pyqtSignal()
    back_requested = pyqtSignal()
    skip_requested = pyqtSignal()
    exit_requested = pyqtSignal()
    full_requested = pyqtSignal()

    TRACK_MS = 120

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self._parent = parent
        self._dark = bool(getattr(parent, "is_dark_mode", False))
        self._panes = tuple(_make_pane(parent) for _ in range(4))
        self._bubble = self._build_bubble(parent)
        self._bubble.installEventFilter(self)
        self._pointer = _Pointer(parent)
        # Esc must work while the person is typing in a highlighted field, so
        # the whole window is watched, not just the bubble.
        parent.installEventFilter(self)
        self._cutout = QRect()
        self._provider: Optional[Callable] = None
        self._visible = False

        self._timer = QTimer(self)
        self._timer.setInterval(self.TRACK_MS)
        self._timer.timeout.connect(self._tick)

    # ------------------------------------------------------------- building
    def _build_bubble(self, parent: QWidget) -> QFrame:
        bubble = QFrame(parent)
        bubble.setObjectName("TourBubble")
        bubble.setStyleSheet(self._bubble_style())
        bubble.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        bubble.hide()

        layout = QVBoxLayout(bubble)
        layout.setContentsMargins(16, 14, 16, 12)
        layout.setSpacing(6)

        self._title = QLabel()
        self._title.setObjectName("TourTitle")
        self._title.setWordWrap(True)
        self._body = QLabel()
        self._body.setWordWrap(True)
        self._hint = QLabel()
        self._hint.setObjectName("TourHint")
        self._hint.setWordWrap(True)
        self._hint.hide()
        self._counter = QLabel()
        self._counter.setObjectName("TourCounter")

        self._header = QWidget(bubble)
        header_row = QHBoxLayout(self._header)
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(6)
        header_row.addWidget(self._title, 1)
        self._exit_button = QPushButton("\u2715")
        self._exit_button.setObjectName("TourExit")
        self._exit_button.setToolTip("Leave the tour")
        self._exit_button.setFixedSize(24, 24)
        header_row.addWidget(self._exit_button, 0, Qt.AlignmentFlag.AlignTop)

        layout.addWidget(self._header)
        layout.addWidget(self._body)
        layout.addWidget(self._hint)

        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(self._counter)
        row.addStretch()
        self._back_button = QPushButton("Back")
        self._skip_button = QPushButton("Skip")
        self._full_button = QPushButton("Take the full tour")
        self._next_button = QPushButton("Next")
        self._next_button.setObjectName("TourNext")
        for button in (self._back_button, self._skip_button, self._full_button,
                       self._next_button):
            row.addWidget(button)
        layout.addLayout(row)

        self._back_button.clicked.connect(self.back_requested)
        self._skip_button.clicked.connect(self.skip_requested)
        self._exit_button.clicked.connect(self.exit_requested)
        self._next_button.clicked.connect(self.next_requested)
        self._full_button.clicked.connect(self.full_requested)
        return bubble

    # ------------------------------------------------------------- tracking
    def _bubble_style(self) -> str:
        return _BUBBLE_STYLE_DARK if self._dark else _BUBBLE_STYLE_LIGHT

    def set_dark(self, dark: bool) -> None:
        """Follow the app theme, including when it changes mid-tour."""
        self._dark = bool(dark)
        self._bubble.setStyleSheet(self._bubble_style())

    def set_provider(self, provider: Optional[Callable]) -> None:
        """``provider() -> QRect`` in the parent's coordinates, re-read while
        the tour is open so scrolling and resizing keep the hole aligned."""
        self._provider = provider

    def _tick(self) -> None:
        if self._provider is not None:
            try:
                self._cutout = self._provider()
            except Exception:
                logger.exception("Tour overlay could not read the target geometry")
        self.sync_geometry()

    # -------------------------------------------------------------- display
    def show_step(self, *, title: str, body: str, counter: str, cutout: QRect,
                  can_back: bool = True, next_label: str = "Next",
                  hint: str = "", show_skip: bool = True,
                  show_full: bool = False, focus_target: bool = False) -> None:
        self._title.setText(title)
        self._body.setText(body)
        self._counter.setText(counter)
        self._hint.setText(hint)
        self._hint.setVisible(bool(hint))
        self._cutout = cutout
        self._back_button.setVisible(can_back)
        self._skip_button.setVisible(show_skip)
        self._full_button.setVisible(show_full)
        self._next_button.setText(next_label)

        # An empty cutout is a blocking state, not a free pass: the panes cover
        # the window so the app underneath cannot be clicked while the bubble
        # explains a screen it could not point at.
        for pane in self._panes:
            pane.show()
            pane.raise_()
        self.sync_geometry()
        self._bubble.show()
        self._bubble.raise_()
        if not focus_target:
            self._bubble.setFocus(Qt.FocusReason.OtherFocusReason)
        if cutout.isValid() and not cutout.isEmpty():
            self._pointer.show()
            self._pointer.raise_()
        self._visible = True
        self._timer.start()

    def set_hint(self, text: str) -> None:
        self._hint.setText(text)
        self._hint.setVisible(bool(text))
        self.sync_geometry()

    def hide_overlay(self) -> None:
        self._timer.stop()
        self._bubble.hide()
        self._pointer.hide()
        for pane in self._panes:
            pane.hide()
        self._visible = False

    def suspend(self) -> None:
        """Hide the tour without forgetting it (a dialog is in the way)."""
        self._timer.stop()
        self._bubble.hide()
        self._pointer.hide()
        for pane in self._panes:
            pane.hide()

    def resume(self) -> None:
        if not self._visible:
            return
        for pane in self._panes:
            pane.show()
            pane.raise_()
        self._bubble.show()
        self._bubble.raise_()
        if self._cutout.isValid() and not self._cutout.isEmpty():
            self._pointer.show()
            self._pointer.raise_()
        self._bubble.setFocus(Qt.FocusReason.OtherFocusReason)
        self._timer.start()

    # ------------------------------------------------------------- geometry
    @property
    def panes(self) -> Tuple[QFrame, ...]:
        return self._panes

    @property
    def bubble(self) -> QFrame:
        return self._bubble

    @property
    def visible(self) -> bool:
        return self._visible

    def sync_geometry(self) -> None:
        bounds = self._parent.rect()
        if bounds.isEmpty():
            return
        for pane, rect in zip(self._panes, split_around(self._cutout, bounds)):
            pane.setGeometry(rect)
        width = min(_BUBBLE_WIDTH, max(240, bounds.width() - 48))
        self._bubble.setFixedWidth(width)
        self._bubble.adjustSize()
        height = self._bubble.height()
        self._bubble.setGeometry(
            bubble_rect(self._cutout, bounds, width, height))
        self._place_pointer()

    def _place_pointer(self) -> None:
        cut, bubble = self._cutout, self._bubble.geometry()
        if not cut.isValid() or cut.isEmpty():
            self._pointer.hide()
            return
        size = _ARROW
        self._pointer.show()
        self._pointer.raise_()
        if bubble.top() >= cut.bottom():
            x = _clamp(cut.center().x() - size // 2,
                       bubble.left() + 12, bubble.right() - 12 - size)
            self._pointer.set_direction("up")
            self._pointer.setGeometry(QRect(x, bubble.top() - size, size, size))
        elif bubble.bottom() <= cut.top():
            x = _clamp(cut.center().x() - size // 2,
                       bubble.left() + 12, bubble.right() - 12 - size)
            self._pointer.set_direction("down")
            self._pointer.setGeometry(QRect(x, bubble.bottom(), size, size))
        else:
            y = _clamp(cut.center().y() - size // 2,
                       bubble.top() + 12, bubble.bottom() - 12 - size)
            if bubble.left() >= cut.right():
                self._pointer.set_direction("left")
                self._pointer.setGeometry(QRect(bubble.left() - size, y, size, size))
            else:
                self._pointer.set_direction("right")
                self._pointer.setGeometry(QRect(bubble.right(), y, size, size))

    # -------------------------------------------------------------- keyboard
    def eventFilter(self, watched, event):
        from PyQt6.QtCore import QEvent
        if event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if (watched is self._parent and self._visible
                    and key == Qt.Key.Key_Escape):
                self.exit_requested.emit()
                return True
            if watched is getattr(self, "_bubble", None):
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                    self.next_requested.emit()
                    return True
                if key == Qt.Key.Key_Escape:
                    self.exit_requested.emit()
                    return True
                if key == Qt.Key.Key_Left and self._back_button.isVisible():
                    self.back_requested.emit()
                    return True
        return super().eventFilter(watched, event)
