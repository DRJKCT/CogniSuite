# slide_card.py
# For CogniFinance -- a slide-in card layer for the Simple Mode screens.
#
# A CardHost covers its parent widget. Pushing a widget onto it slides a panel in
# from the right over a dimmed scrim; popping the last one slides it away. Cards
# stack: pushing while one is showing swaps the panel's page (a Back button
# returns to the one beneath), so "More -> Add holding" and "Back" feel like
# navigation rather than a pile of windows.
#
# It knows nothing about investments or any other screen: whatever widget is
# pushed is shown as-is. It never sets colours (apart from the neutral dimming
# scrim); the screen that owns it supplies a stylesheet through set_look().
#
# Animation is a nicety, never a requirement:
#   * CardHost.animations_enabled = False makes every transition instant (tests,
#     reduced motion). It is read at the moment of each transition.
#   * An animation in progress is finished at once if another transition starts,
#     so a quick double-click can't leave a half-slid panel behind.
#   * Only the panel's position and the scrim's opacity are animated. No graphics
#     effects: they interfere with combo-box popups and text rendering.

from typing import List, Optional, Tuple

from PyQt6.QtCore import (
    QAbstractAnimation, QEasingCurve, QEvent, QObject, QParallelAnimationGroup, QPoint, QPropertyAnimation, Qt,
    QVariantAnimation, pyqtSignal,
)
from PyQt6.QtGui import QColor, QKeySequence, QPainter, QShortcut
from PyQt6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QStackedWidget, QVBoxLayout, QWidget

MIN_PANEL_WIDTH = 380
MAX_PANEL_WIDTH = 560
PANEL_FRACTION = 0.45
SCRIM_ALPHA = 90          # out of 255


class CardHost(QWidget):
    closed = pyqtSignal()                 # the last card has gone
    depth_changed = pyqtSignal(int)

    animations_enabled = True             # class-wide switch; set False for tests or reduced motion
    DURATION_MS = 220

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("CardHost")
        self._entries: List[Tuple[QWidget, str, bool]] = []       # (widget, title, disposable)
        self._scrim = 0.0
        self._animation: Optional[QAbstractAnimation] = None
        self._after_animation = None

        self.panel = QFrame(self)
        self.panel.setObjectName("CardPanel")
        outer = QVBoxLayout(self.panel)
        outer.setContentsMargins(16, 12, 16, 16)
        outer.setSpacing(10)
        header = QHBoxLayout()
        self.back_button = QPushButton("\u2039 Back")
        self.back_button.setObjectName("BackButton")
        self.back_button.setFlat(True)
        self.back_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.back_button.clicked.connect(self.pop)
        self.title_label = QLabel()
        self.title_label.setObjectName("CardHeading")
        header.addWidget(self.back_button)
        header.addWidget(self.title_label, 1)
        outer.addLayout(header)
        self.body = QStackedWidget()
        outer.addWidget(self.body, 1)

        self.escape_shortcut = QShortcut(QKeySequence("Esc"), self.panel)
        self.escape_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.escape_shortcut.activated.connect(self.pop)

        parent.installEventFilter(self)
        self.setGeometry(parent.rect())
        self.hide()

    # ----- what is showing -----

    def depth(self) -> int:
        return len(self._entries)

    def current(self) -> Optional[QWidget]:
        return self._entries[-1][0] if self._entries else None

    def titles(self) -> List[str]:
        return [title for _w, title, _d in self._entries]

    # ----- navigation -----

    def push(self, widget: QWidget, title: str, disposable: bool = False):
        """Show `widget` on a card. `disposable` widgets are deleted when the card
        goes; others (pages the screen keeps) are only detached."""
        self._finish_animation()
        first = not self._entries
        if self._entries:
            self._entries[-1][0].hide()
        self._entries.append((widget, title, disposable))
        self.body.addWidget(widget)
        self.body.setCurrentWidget(widget)
        widget.show()
        self._refresh_header()
        self.depth_changed.emit(self.depth())
        if first:
            self._open()
        focus = getattr(widget, "focus_first", None)
        if callable(focus):
            focus()

    def pop(self):
        """Go back one card; closing the last one slides the panel away."""
        if not self._entries:
            return
        self._finish_animation()
        widget, _title, disposable = self._entries.pop()

        def detach():
            self.body.removeWidget(widget)
            if disposable:
                widget.deleteLater()
            else:
                widget.hide()
                widget.setParent(None)
        self.depth_changed.emit(self.depth())
        if self._entries:
            detach()
            top = self._entries[-1][0]
            self.body.setCurrentWidget(top)
            top.show()
            self._refresh_header()
        else:
            self._close(detach)           # the content stays put while the panel slides away

    def clear(self):
        """Close every card (the panel slides away once)."""
        while len(self._entries) > 1:
            self.pop()
        self.pop()

    def _refresh_header(self):
        if not self._entries:
            return
        self.title_label.setText(self._entries[-1][1])
        self.back_button.setText("\u2039 Back" if len(self._entries) > 1 else "\u2715 Close")

    # ----- look -----

    def set_look(self, stylesheet_text: str):
        self.setStyleSheet(stylesheet_text)

    # ----- geometry -----

    def panel_width(self) -> int:
        return max(MIN_PANEL_WIDTH, min(MAX_PANEL_WIDTH, int(self.width() * PANEL_FRACTION)))

    def _resting_pos(self) -> QPoint:
        return QPoint(self.width() - self.panel_width(), 0)

    def _hidden_pos(self) -> QPoint:
        return QPoint(self.width(), 0)

    def _place_panel(self, pos: QPoint):
        self.panel.setGeometry(pos.x(), pos.y(), self.panel_width(), self.height())

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if obj is self.parent() and event.type() == QEvent.Type.Resize:
            self.setGeometry(self.parent().rect())
        return super().eventFilter(obj, event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._entries and self._animation is None:
            self._place_panel(self._resting_pos())

    # ----- the scrim -----

    def _set_scrim(self, value: float):
        self._scrim = float(value)
        self.update()

    def paintEvent(self, event):
        if self._scrim > 0:
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor(0, 0, 0, int(SCRIM_ALPHA * self._scrim)))

    def mousePressEvent(self, event):
        """A click on the dimmed area (outside the panel) closes the cards."""
        if self._entries and not self.panel.geometry().contains(event.position().toPoint()):
            self.clear()
            return
        super().mousePressEvent(event)

    # ----- opening and closing -----

    def _open(self):
        self.setGeometry(self.parent().rect())
        self.show()
        self.raise_()
        if not self.animations_enabled:
            self._place_panel(self._resting_pos())
            self._set_scrim(1.0)
            return
        self._place_panel(self._hidden_pos())
        self._set_scrim(0.0)
        self._animate(self._hidden_pos(), self._resting_pos(), 0.0, 1.0, QEasingCurve.Type.OutCubic, then=None)

    def _close(self, detach=None):
        def finished():
            if detach is not None:
                detach()
            self.hide()
            self.closed.emit()
        if not self.animations_enabled:
            self._set_scrim(0.0)
            finished()
            return
        self._animate(self.panel.pos(), self._hidden_pos(), self._scrim, 0.0, QEasingCurve.Type.InCubic, then=finished)

    def _animate(self, start: QPoint, end: QPoint, scrim_from: float, scrim_to: float, curve, then):
        slide = QPropertyAnimation(self.panel, b"pos")
        slide.setDuration(self.DURATION_MS)
        slide.setStartValue(start)
        slide.setEndValue(end)
        slide.setEasingCurve(curve)
        fade = QVariantAnimation(self)
        fade.setDuration(self.DURATION_MS)
        fade.setStartValue(scrim_from)
        fade.setEndValue(scrim_to)
        fade.valueChanged.connect(self._set_scrim)
        group = QParallelAnimationGroup(self)
        group.addAnimation(slide)
        group.addAnimation(fade)
        self._animation = group
        self._after_animation = then
        group.finished.connect(self._animation_done)
        group.start()

    def _animation_done(self):
        group, then = self._animation, self._after_animation
        self._animation = self._after_animation = None
        if group is not None:
            group.deleteLater()
        if then is not None:
            then()

    def _finish_animation(self):
        """Jump an animation in progress to its end, running what follows it."""
        group = self._animation
        if group is None:
            return
        group.stop()
        for i in range(group.animationCount()):
            child = group.animationAt(i)
            end = child.endValue()
            if isinstance(child, QPropertyAnimation):
                self.panel.move(end)
            else:
                self._set_scrim(end)
        self._animation_done()

    def is_animating(self) -> bool:
        return self._animation is not None
