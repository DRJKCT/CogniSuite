"""
tour_checklist.py ver 0.1
For CogniFinance ver 0.9.73

The Pro tutorials checklist: one row per tab, in sidebar order, with what is
done, visited or still to do. It is modal, and hidden for the whole of a tour,
so nothing behind it can be clicked; it owns no tour state -- selecting a row
emits the tour id and the app decides what happens next.
"""
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (QDialog, QHBoxLayout, QLabel, QListWidget,
                             QListWidgetItem, QPushButton, QVBoxLayout)

import tour_engine as E


class ProTutorialChecklist(QDialog):
    tour_chosen = pyqtSignal(str)

    def __init__(self, parent, order):
        super().__init__(parent)
        self.setWindowTitle("Tutorials")
        self.setModal(True)
        self.resize(460, 540)
        self._order = list(order)

        layout = QVBoxLayout(self)
        title = QLabel("Pro tutorials")
        title.setStyleSheet("font-size: 15px; font-weight: 700;")
        layout.addWidget(title)
        note = QLabel("Practice data — your books are untouched. Take one tab "
                      "at a time; the list keeps your place.")
        note.setWordWrap(True)
        note.setStyleSheet("color: #6B7280; font-size: 11px;")
        layout.addWidget(note)

        self.summary = QLabel("")
        self.summary.setStyleSheet("color: #6B7280; font-size: 11px;")
        layout.addWidget(self.summary)

        self.list = QListWidget()
        layout.addWidget(self.list, 1)

        row = QHBoxLayout()
        row.addStretch()
        self.start_button = QPushButton("Start selected tour")
        self.start_button.setObjectName("PrimaryButton")
        self.close_button = QPushButton("Close")
        row.addWidget(self.start_button)
        row.addWidget(self.close_button)
        layout.addLayout(row)

        self.list.itemDoubleClicked.connect(self._start)
        self.start_button.clicked.connect(self._start)
        self.close_button.clicked.connect(self.reject)
        self.refresh_progress()

    def refresh_progress(self, progress=None):
        if progress is None:
            progress = E.UiConfigProgress().load()
        self.list.clear()
        first_todo = None
        done = 0
        for slug, name, tour_id in self._order:
            if progress.get(f"{tour_id}_completed"):
                state = "done"
                done += 1
            elif progress.get(f"{tour_id}_visited"):
                state = "visited"
            else:
                state = "to do"
            item = QListWidgetItem(f"{name}  —  {state}")
            item.setData(Qt.ItemDataRole.UserRole, tour_id)
            self.list.addItem(item)
            if state == "to do" and first_todo is None:
                first_todo = item
        self.summary.setText(f"{done} of {len(self._order)} done")
        if first_todo is not None:
            self.list.setCurrentItem(first_todo)

    def _start(self, *_args):
        item = self.list.currentItem()
        if item is not None:
            self.tour_chosen.emit(item.data(Qt.ItemDataRole.UserRole))
