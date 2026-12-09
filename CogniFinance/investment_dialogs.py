# investment_dialogs.py
# For CogniFinance -- the modal dialog that hosts one shared action form
# (investment_forms.py), used by both the Pro and Simple Investments screens.
#
# A dialog closes on success and stays open on a refusal, with everything that
# was typed still there. The form owns the fields, the checks and the engine
# call; this only decides how a result is shown:
#   * INVALID  -> a warning "Invalid input" naming the field;
#   * REFUSED  -> a warning (under the form's own title when it has one), with
#                 the engine's words passed through `message_filter` (Simple
#                 uses it to swap Pro-only advice for advice it can follow);
#   * NO_CHANGE -> an information box "No change";
#   * CONFIRM  -> the question, put once; nothing changes unless the answer is yes;
#   * CANCELLED -> nothing at all (the person backed out of the lot picker).
# On success the dialog accepts and keeps the engine's message in `result`, for
# a screen that wants to repeat it ("Recorded ...").
#
# The same form can also sit on a card (ActionFormCard) instead of in a dialog:
# Simple's slide-in cards use it. Dialog and card share one piece of logic for
# showing a result (_SubmitsForm), so they cannot disagree about what a refusal
# or a confirmation looks like.
#
# One small dialog class per form, named for the action, so a screen, a test or a
# script can tell which dialog opened. They add nothing but the name.

from typing import Callable, List, Optional, Tuple

from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QHBoxLayout, QMessageBox, QPushButton, QVBoxLayout, QWidget

from investment_forms import (
    ActionForm, BuyForm, SellForm, IncomeForm, DripForm, SplitForm, UndoForm, AddHoldingForm, ImportSettingsForm,
    CryptoBuyForm, CryptoSellForm, CryptoTransferForm, CryptoRewardForm, CryptoUndoForm, CryptoAddWalletForm,
    CryptoAddHoldingForm, CryptoImportSettingsForm,
)
from investment_support import INVALID, CANCELLED, NO_CHANGE, run_with_confirmation


class _SubmitsForm:
    """Submit `self.form` (or another action of it) and show the outcome. The host
    supplies `_succeeded(message)` and, optionally, `_message_filter`."""

    form: ActionForm
    _message_filter: Callable[[str], str]

    def _submit(self, action: Optional[Callable[[bool], object]] = None):
        action = action or (lambda confirmed: self.form.submit(confirmed))
        result = run_with_confirmation(
            action,
            lambda title, text: QMessageBox.question(self, title, text) == QMessageBox.StandardButton.Yes)
        if result.outcome == INVALID:
            QMessageBox.warning(self, "Invalid input", result.message)
        elif result.outcome == CANCELLED:
            return
        elif result.ok:
            self._succeeded(result.message)
        elif result.outcome == NO_CHANGE:
            QMessageBox.information(self, "No change", result.message)
        else:
            QMessageBox.warning(self, result.title or "Failed", self._message_filter(result.message))


class ActionFormDialog(_SubmitsForm, QDialog):
    def __init__(self, form: ActionForm, parent=None, ok_text: Optional[str] = None,
                 message_filter: Optional[Callable[[str], str]] = None):
        super().__init__(parent)
        self.form = form
        self._message_filter = message_filter or (lambda text: text)
        self.result = ""                    # the engine's message after a success
        self.setWindowTitle(form.title)
        self.setMinimumWidth(380)
        outer = QVBoxLayout(self)
        outer.addWidget(form)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        if ok_text:
            self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText(ok_text)
        self.buttons.accepted.connect(self._on_ok)
        self.buttons.rejected.connect(self.reject)
        outer.addWidget(self.buttons)

    def set_look(self, stylesheet_text: str, is_dark: bool):
        """Style the dialog (the host screen decides how) and pass the theme to
        the form's themed combo boxes."""
        self.setStyleSheet(stylesheet_text)
        self.form.apply_theme(is_dark)

    def _on_ok(self):
        self._submit()

    def _succeeded(self, message: str):
        self.result = message
        self.accept()


class ActionFormCard(_SubmitsForm, QWidget):
    """The same form on a card. `succeeded(message)` fires on success and
    `cancelled()` on Cancel; closing the card is the host's job. A card can offer
    more than one action over one form (`actions` is [(caption, action)], where
    an action takes `confirmed` and returns a FormResult); by default it has the
    form's own single action, captioned `ok_text`."""

    succeeded = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, form: ActionForm, parent=None, ok_text: Optional[str] = None,
                 message_filter: Optional[Callable[[str], str]] = None,
                 actions: Optional[List[Tuple[str, Callable[[bool], object]]]] = None):
        super().__init__(parent)
        self.form = form
        self.title = form.title
        self._message_filter = message_filter or (lambda text: text)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(form)
        outer.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("SecondaryButton")
        self.cancel_button.clicked.connect(self._on_cancel)
        row.addWidget(self.cancel_button)
        self.action_buttons: List[QPushButton] = []
        for caption, action in (actions or [(ok_text or form.caption, None)]):
            button = QPushButton(caption)
            button.setObjectName("PrimaryButton")
            button.clicked.connect(lambda _checked=False, a=action: self._submit(a))
            row.addWidget(button)
            self.action_buttons.append(button)
        outer.addLayout(row)

    def _on_ok(self):
        """The card's main action (the first button)."""
        self.action_buttons[0].click()

    def _on_cancel(self):
        self.cancelled.emit()

    def _succeeded(self, message: str):
        self.succeeded.emit(message)

    def focus_first(self):
        self.form.focus_first()

    def apply_theme(self, is_dark: bool):
        self.form.apply_theme(is_dark)


class BuyDialog(ActionFormDialog):
    pass


class SellDialog(ActionFormDialog):
    """For a SPECIFIC-method holding, recording the sale opens the lot picker
    (or use Select lots...), because the engine refuses a specific-lot sale
    without a selection."""


class DividendDialog(ActionFormDialog):
    pass


class DripDialog(ActionFormDialog):
    pass


class SplitDialog(ActionFormDialog):
    pass


class UndoDialog(ActionFormDialog):
    pass


class AddHoldingDialog(ActionFormDialog):
    pass


class InvestmentImportSettingsDialog(ActionFormDialog):
    """The choices that go with an investment CSV import. The form makes no
    engine call; accepting means an import can go ahead."""


class CryptoBuyDialog(ActionFormDialog):
    pass


class CryptoSellDialog(ActionFormDialog):
    """Like SellDialog: a SPECIFIC-method holding opens the lot picker on recording."""


class CryptoTransferDialog(ActionFormDialog):
    pass


class CryptoRewardDialog(ActionFormDialog):
    pass


class CryptoUndoDialog(ActionFormDialog):
    pass


class CryptoAddWalletDialog(ActionFormDialog):
    pass


class CryptoAddHoldingDialog(ActionFormDialog):
    pass


class CryptoImportSettingsDialog(ActionFormDialog):
    """The choices that go with a crypto CSV import. The form makes no engine
    call; accepting means an import can go ahead."""


DIALOG_FOR_FORM = {
    BuyForm: BuyDialog, SellForm: SellDialog, IncomeForm: DividendDialog, DripForm: DripDialog,
    SplitForm: SplitDialog, UndoForm: UndoDialog, AddHoldingForm: AddHoldingDialog,
    ImportSettingsForm: InvestmentImportSettingsDialog,
    CryptoBuyForm: CryptoBuyDialog, CryptoSellForm: CryptoSellDialog, CryptoTransferForm: CryptoTransferDialog,
    CryptoRewardForm: CryptoRewardDialog, CryptoUndoForm: CryptoUndoDialog,
    CryptoAddWalletForm: CryptoAddWalletDialog, CryptoAddHoldingForm: CryptoAddHoldingDialog,
    CryptoImportSettingsForm: CryptoImportSettingsDialog,
}


def make_dialog(form: ActionForm, parent=None, **kwargs) -> ActionFormDialog:
    """The dialog class that belongs to this kind of form."""
    return DIALOG_FOR_FORM[type(form)](form, parent, **kwargs)
