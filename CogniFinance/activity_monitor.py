"""
activity_monitor.py ver 0.1
For CogniFinance ver 0.9.73

What counts as user activity, watched application-wide.

The idle timer used to be reset by BudgetApp.eventFilter, installed on the
main window. Two things were wrong with that: a window-level filter never
sees events delivered to child widgets (typing in a table or an editor did
not count), and BudgetApp defined eventFilter twice, so the activity branch
was dead code. The monitor is installed on the QApplication instead, so any
input anywhere in the app counts, and it is the single owner of that rule.
"""
from PyQt6.QtCore import QEvent, QObject
from PyQt6.QtWidgets import QApplication

#: Event types that mean the user is present. Kept out of the widget layer
#: so both the app and the tests read the same list.
ACTIVITY_EVENT_TYPES = frozenset({
    QEvent.Type.MouseMove,
    QEvent.Type.MouseButtonPress,
    QEvent.Type.MouseButtonRelease,
    QEvent.Type.MouseButtonDblClick,
    QEvent.Type.KeyPress,
    QEvent.Type.KeyRelease,
    QEvent.Type.Wheel,
    QEvent.Type.TouchBegin,
    QEvent.Type.TouchUpdate,
    QEvent.Type.TouchEnd,
})


class ActivityMonitor(QObject):
    """Calls ``on_activity`` for any user input delivered to the application."""

    def __init__(self, on_activity, parent=None):
        super().__init__(parent)
        self._on_activity = on_activity
        self._installed = False

    @property
    def installed(self) -> bool:
        return self._installed

    def install(self) -> None:
        if self._installed:
            return
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            self._installed = True

    def uninstall(self) -> None:
        if not self._installed:
            return
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        self._installed = False

    def eventFilter(self, obj, event):
        if event.type() in ACTIVITY_EVENT_TYPES:
            self._on_activity()
        return False
