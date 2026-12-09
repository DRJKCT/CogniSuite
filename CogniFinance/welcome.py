"""
welcome.py ver 0.2
For CogniFinance ver 0.9.73

The one-time first-run choice.

CogniFinance opens in the full view (DEFAULT_SIMPLE_MODE is False), so a
brand-new user has to be told the simplified view exists and choose between
the two views. This dialog does both once: pick Simple or Pro, then take
that mode's tutorial or explore on your own. It is never shown
automatically again; both tutorials stay in Settings.
"""
import logging
from typing import Optional

from PyQt6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
)

import tour_engine


SIMPLE_TUTORIAL_NOTE = (
    "A hands-on walk through the simple view, using practice data. "
    "Nothing you do in it touches your real books."
)
PRO_TUTORIAL_NOTE = (
    "Short, hands-on tours of each Pro screen, one at a time, using practice "
    "data. The list keeps your place."
)


class WelcomeDialog(QDialog):
    """Ask for the view and offer its tutorial in one screen.

    ``mode_chosen`` stays None until a finishing button is pressed, so
    closing the window changes neither the mode nor the tutorial. Choosing
    Simple (the preselected default) or Pro only changes which tutorial is
    offered; nothing is persisted by this widget.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.mode_chosen: Optional[bool] = None
        self.take_tutorial = False

        self.setWindowTitle("Welcome to CogniFinance")
        self.setModal(True)
        self.setMinimumWidth(580)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 18)
        layout.setSpacing(10)

        title = QLabel("Welcome to CogniFinance")
        title.setStyleSheet("font-size: 18px; font-weight: 700;")
        layout.addWidget(title)

        intro = QLabel(
            "Both views read the same books. Simple shows less at once; Pro "
            "shows every screen and control. You can change this any time in "
            "Settings.")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        choose = QLabel("Choose your view")
        choose.setStyleSheet("font-weight: 700;")
        layout.addWidget(choose)

        self.simple_radio = QRadioButton("Simple")
        self.simple_radio.setAccessibleDescription(
            "Everyday money tracking with fewer details on screen.")
        self.pro_radio = QRadioButton("Pro")
        self.pro_radio.setAccessibleDescription(
            "Every screen and control in full.")
        self._mode_group = QButtonGroup(self)
        self._mode_group.addButton(self.simple_radio)
        self._mode_group.addButton(self.pro_radio)

        layout.addWidget(self.simple_radio)
        simple_description = QLabel(
            "Home, Money, Plans, Reports, Investments, Taxes and Mobile "
            "Sync, with less detail on screen.")
        simple_description.setWordWrap(True)
        simple_description.setObjectName("Muted")
        simple_description.setContentsMargins(24, 0, 0, 0)
        layout.addWidget(simple_description)

        layout.addWidget(self.pro_radio)
        pro_description = QLabel(
            "Every screen in full, including Reconciliation, Charts, "
            "Category Rules and the Audit Log.")
        pro_description.setWordWrap(True)
        pro_description.setObjectName("Muted")
        pro_description.setContentsMargins(24, 0, 0, 0)
        layout.addWidget(pro_description)

        tutorial_heading = QLabel("Tutorial (optional)")
        tutorial_heading.setStyleSheet("font-weight: 700;")
        layout.addWidget(tutorial_heading)

        self.tutorial_note = QLabel("")
        self.tutorial_note.setWordWrap(True)
        self.tutorial_note.setObjectName("Muted")
        layout.addWidget(self.tutorial_note)

        buttons = QHBoxLayout()
        self.explore_button = QPushButton("Explore on my own")
        self.explore_button.clicked.connect(self._explore)
        self.tutorial_button = QPushButton("")
        self.tutorial_button.setDefault(True)
        self.tutorial_button.clicked.connect(self._take_tutorial)
        buttons.addStretch()
        buttons.addWidget(self.explore_button)
        buttons.addWidget(self.tutorial_button)
        layout.addLayout(buttons)

        self.footer_label = QLabel(
            "Both tutorials can be replayed any time in Settings.")
        self.footer_label.setWordWrap(True)
        self.footer_label.setObjectName("Muted")
        layout.addWidget(self.footer_label)

        self.simple_radio.setChecked(True)
        self.simple_radio.toggled.connect(self._refresh_tutorial_offer)
        self.pro_radio.toggled.connect(self._refresh_tutorial_offer)
        self._refresh_tutorial_offer()
        self.simple_radio.setFocus()

    def _selected_is_simple(self) -> bool:
        return self.simple_radio.isChecked()

    def _refresh_tutorial_offer(self, *_ignored):
        if self._selected_is_simple():
            self.tutorial_note.setText(SIMPLE_TUTORIAL_NOTE)
            self.tutorial_button.setText("Take the 2-minute tour")
        else:
            self.tutorial_note.setText(PRO_TUTORIAL_NOTE)
            self.tutorial_button.setText("Open Pro tutorials")

    def _take_tutorial(self):
        self.mode_chosen = self._selected_is_simple()
        self.take_tutorial = True
        self.accept()

    def _explore(self):
        self.mode_chosen = self._selected_is_simple()
        self.take_tutorial = False
        self.accept()


def offer_onboarding(window, store=None, dialog_factory=None,
                     force: bool = False) -> Optional[bool]:
    """Show the one-time welcome screen and act on the choice.

    ``force`` is for the temporary Settings test control: it bypasses the
    once-only gate but keeps the rest of the flow identical, including
    recording the offer afterwards.

    Order matters: the mode is applied and persisted before the tutorial
    starts, because the Simple tour and the Pro tutorials each assume the
    app is already in their mode. A failure to record the offer is logged
    but never blocks an accepted tutorial.
    """
    store = store if store is not None else tour_engine.UiConfigProgress()
    if not force and not tour_engine.should_offer(store.load()):
        return None

    factory = dialog_factory or WelcomeDialog
    dialog = factory(window)
    dialog.exec()

    chosen = dialog.mode_chosen
    if chosen is not None:
        window._apply_simple_mode(bool(chosen), persist=True)

    try:
        tour_engine.mark_offered(store)
    except Exception as error:
        logging.warning(f"Could not record the onboarding offer: {error}")

    if dialog.take_tutorial:
        if chosen is True:
            window.start_tour("core")
        elif chosen is False:
            window.open_pro_tutorials()
    return chosen
