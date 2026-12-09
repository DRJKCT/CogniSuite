"""
tour_runner.py ver 0.1
For CogniFinance ver 0.9.73

The runner: turns the current step into a highlighted control, waits for
the real action, and moves the tour on.

It owns no copy of the app's data. It reads the step list from
tour_steps.py, asks tour_engine.py where the cursor is, and drives the
panes and bubble in tour_overlay.py. The practice-ledger swap happens
before the runner starts (see BudgetApp.start_tour), so a step's writes
land on demo data by construction.
"""
import logging
from typing import Dict, Optional

from PyQt6.QtCore import QObject, QPoint, QRect, QTimer, Qt, pyqtSignal
from PyQt6.QtWidgets import QAbstractScrollArea, QApplication, QWidget

import tour_engine as E

logger = logging.getLogger(__name__)


class TourRunner(QObject):
    finished = pyqtSignal(str)          # tour id, completed
    exited = pyqtSignal(str)            # tour id, left part-way
    full_tour_requested = pyqtSignal()

    POLL_MS = 200
    HINT_AFTER_MS = 8000

    def __init__(self, app, overlay, store, tours: Dict[str, E.Tour], parent=None):
        super().__init__(parent or app)
        self._app = app
        self._overlay = overlay
        self._store = store
        self._tours = tours
        self._state: Optional[E.TourState] = None
        self._beat = 0
        self._target: Optional[QWidget] = None
        self._connection = None
        self._suspended = False
        self._probe_was_false = True
        self._shown_warning = ""
        self._finishing_by_skip = False
        self.completed_normally = True

        self._poll = QTimer(self)
        self._poll.setInterval(self.POLL_MS)
        self._poll.timeout.connect(self._poll_check)
        self._watch = QTimer(self)
        self._watch.setInterval(self.POLL_MS)
        self._watch.timeout.connect(self._watch_modals)
        self._hint = QTimer(self)
        self._hint.setSingleShot(True)
        self._hint.timeout.connect(self._show_hint)

        self._overlay.set_provider(self._cutout)
        self._overlay.next_requested.connect(self.next)
        self._overlay.back_requested.connect(self.back)
        self._overlay.skip_requested.connect(self.skip)
        self._overlay.exit_requested.connect(self.exit_tour)
        self._overlay.full_requested.connect(self.full_tour_requested)

    # ------------------------------------------------------------------ api
    @property
    def state(self) -> Optional[E.TourState]:
        return self._state

    @property
    def beat_index(self) -> int:
        return self._beat

    def start(self, tour_id: str, step_id: Optional[str] = None) -> None:
        tour = self._tours.get(tour_id)
        if tour is None:
            raise ValueError(f"Unknown tour {tour_id!r}")
        resume = step_id or E.resume_step(self._store.load(), tour_id)
        self._finishing_by_skip = False
        self.completed_normally = True
        self._state = E.TourState(tour, resume)
        self._watch.start()
        self._enter()

    def next(self) -> None:
        if self._state is None:
            return
        step = self._state.step
        if step is None:
            return
        if step.is_finale:
            self._finish()
            return
        # Inside a guided entry, Next moves one beat and keeps the step open.
        # Skip is the only control that abandons the whole step. A gated beat
        # cannot be passed with a value that does not match.
        beats = step.all_beats()
        beat = beats[min(self._beat, len(beats) - 1)]
        if beat.warning is not None and not self._probe(beat):
            self._shown_warning = self._warning(beat)
            self._overlay.set_hint(self._shown_warning)
            return
        # A beat that waits on a real action cannot be stepped past: doing so
        # leaves the next step with nothing to point at. Skip is the way out.
        # This covers signal beats and polled action beats that carry no
        # warning (a warning-gated poll validates above instead).
        if beat.signal is not None or (beat.poll is not None and beat.warning is None):
            self._overlay.set_hint(
                beat.hint or "Finish this step on the screen, then continue.")
            return
        if len(beats) > 1:
            self._advance_beat()
        else:
            self._advance_step()

    def back(self) -> None:
        if self._state is None:
            return
        if self._beat > 0:
            self._beat -= 1
            self._show()
            return
        if self._state.back():
            self._beat = 0
            step = self._state.step
            if step is not None:
                E.note_started(self._store, self._state.tour.id, step.id)
                self._navigate(step.screen)
            self._show()

    def skip(self) -> None:
        if self._state is not None:
            step = self._state.step
            self._finishing_by_skip = bool(step is not None and step.is_finale)
            self._advance_step()

    def start_full(self) -> None:
        """Switch from the core tour to the full one, closing the core out."""
        if self._state is not None:
            E.note_finished(self._store, self._state.tour.id)
        self.start(E.TOUR_FULL)

    def exit_tour(self) -> None:
        if self._state is None:
            return
        tour_id = self._state.tour.id
        self._stop_everything()
        self.exited.emit(tour_id)

    # ------------------------------------------------------------- moving on
    def _enter(self) -> None:
        if self._state is None:
            return
        step = self._state.step
        if step is None:
            self._finish()
            return
        self._beat = 0
        E.note_started(self._store, self._state.tour.id, step.id)
        self._navigate(step.screen)
        self._show()

    def _advance_step(self) -> None:
        if self._state is None:
            return
        self._disconnect_wait()
        self._poll.stop()
        if self._state.advance():
            self._enter()
        else:
            self._finish()

    def _advance_beat(self) -> None:
        if self._state is None:
            return
        step = self._state.step
        beats = step.all_beats() if step else ()
        self._disconnect_wait()
        self._poll.stop()
        self._hint.stop()
        self._overlay.set_hint("")
        self._shown_warning = ""
        if self._beat + 1 < len(beats):
            self._beat += 1
            self._show()
        else:
            self._advance_step()

    def _finish(self) -> None:
        if self._state is None:
            return
        tour_id = self._state.tour.id
        self.completed_normally = not self._finishing_by_skip
        if self.completed_normally:
            E.note_finished(self._store, tour_id)
        self._stop_everything()
        self.finished.emit(tour_id)

    def _stop_everything(self) -> None:
        self._disconnect_wait()
        self._poll.stop()
        self._hint.stop()
        self._watch.stop()
        self._overlay.hide_overlay()
        self._state = None
        self._target = None
        self._suspended = False

    # ---------------------------------------------------------------- show
    def _show(self) -> None:
        if self._state is None:
            return
        step = self._state.step
        if step is None:
            self._finish()
            return
        beats = step.all_beats()
        beat = beats[min(self._beat, len(beats) - 1)]

        self._disconnect_wait()
        self._poll.stop()
        self._hint.stop()
        self._overlay.set_hint("")
        self._shown_warning = ""

        self._target = self._resolve(beat, step)
        if self._target is not None:
            self._ensure_visible(self._target)

        focus_target = bool(beat.poll is not None and self._target is not None)
        self._overlay.show_step(
            title=step.title,
            body=beat.prompt,
            counter=f"Step {self._state.number} of {self._state.total}",
            cutout=self._cutout(),
            can_back=self._beat > 0 or self._state.index > 0,
            next_label=step.next_label,
            hint=beat.hint,
            show_full=step.is_finale and self._state.tour.id == E.TOUR_CORE,
            focus_target=focus_target,
        )
        if focus_target:
            self._target.setFocus(Qt.FocusReason.OtherFocusReason)
        if beat.hint and beat.warning is None:
            self._hint.start(self.HINT_AFTER_MS)

        self._probe_was_false = True
        if beat.poll is not None:
            self._probe_was_false = not self._probe(beat)

        if beat.signal is not None:
            emitter, name = beat.signal
            try:
                signal = getattr(emitter(self._app), name)
                signal.connect(self._on_wait)
                self._connection = (signal, self._on_wait)
            except Exception:
                logger.exception("Tour step %s could not connect its signal", step.id)
        if beat.poll is not None:
            self._poll.start()

    def _resolve(self, beat, step) -> Optional[QWidget]:
        getter = beat.target or step.target
        if getter is None:
            return None
        try:
            target = getter(self._app)
        except Exception:
            logger.exception("Tour step %s could not find its target", step.id)
            return None
        return target if isinstance(target, QWidget) else None

    def _cutout(self) -> QRect:
        widget = self._target
        if widget is None:
            return QRect()
        try:
            if not widget.isVisible():
                return QRect()
            origin = widget.mapTo(self._app, QPoint(0, 0))
            return QRect(origin, widget.size())
        except Exception:
            logger.exception("Tour overlay could not place its target")
            return QRect()

    @staticmethod
    def _ensure_visible(widget: QWidget) -> None:
        parent = widget.parentWidget()
        while parent is not None:
            if isinstance(parent, QAbstractScrollArea):
                parent.ensureWidgetVisible(widget, 40, 40)
            parent = parent.parentWidget()

    # ------------------------------------------------------------- waiting
    def _on_wait(self, *_args) -> None:
        if self._check():
            self._advance_beat()
            return
        if self._state is None:
            return
        step = self._state.step
        beats = step.all_beats() if step else ()
        if not beats:
            return
        beat = beats[min(self._beat, len(beats) - 1)]
        if beat.warning is not None:
            self._shown_warning = self._warning(beat)
            self._overlay.set_hint(self._shown_warning)

    def _poll_check(self) -> None:
        if self._state is None or self._suspended:
            return
        step = self._state.step
        if step is None:
            return
        beats = step.all_beats()
        beat = beats[min(self._beat, len(beats) - 1)]
        if self._probe(beat):
            # Edge-triggered: a value that was already right when the beat
            # opened does not advance it, so Back cannot bounce forward.
            if self._probe_was_false:
                self._advance_beat()
            return
        self._probe_was_false = True
        if beat.warning is not None:
            text = self._warning(beat)
            if text != self._shown_warning:
                self._shown_warning = text
                self._overlay.set_hint(text)

    def _probe(self, beat) -> bool:
        probe = beat.poll or beat.check
        if probe is None:
            return False
        try:
            return bool(probe(self._app))
        except Exception:
            return False

    def _warning(self, beat) -> str:
        try:
            return beat.warning(self._app) or ""
        except Exception:
            logger.exception("Tour step %s could not build its warning", self._state.step.id)
            return ""

    def _check(self) -> bool:
        if self._state is None:
            return False
        step = self._state.step
        if step is None:
            return False
        beats = step.all_beats()
        beat = beats[min(self._beat, len(beats) - 1)]
        if beat.check is None:
            return True
        try:
            return bool(beat.check(self._app))
        except Exception:
            logger.exception("Tour step %s could not verify its action", step.id)
            return False

    def _disconnect_wait(self) -> None:
        if self._connection is not None:
            signal, slot = self._connection
            try:
                signal.disconnect(slot)
            except Exception:
                pass
            self._connection = None

    def _show_hint(self) -> None:
        if self._state is None:
            return
        step = self._state.step
        beats = step.all_beats() if step else ()
        if not beats:
            return
        beat = beats[min(self._beat, len(beats) - 1)]
        if beat.hint:
            self._overlay.set_hint(beat.hint)

    # -------------------------------------------------------------- modals
    def _watch_modals(self) -> None:
        """A dialog opened by a step sits above the overlay and blocks it.

        Hide the tour while one is up, and put it back when the dialog
        closes, so Assign money and the transaction editor work normally.
        """
        if self._state is None:
            return
        modal = QApplication.activeModalWidget()
        if modal is not None and not self._suspended:
            self._suspended = True
            self._poll.stop()
            self._overlay.suspend()
        elif modal is None and self._suspended:
            self._suspended = False
            self._overlay.resume()
            step = self._state.step
            beats = step.all_beats() if step else ()
            if beats and beats[min(self._beat, len(beats) - 1)].poll is not None:
                self._poll.start()

    # ----------------------------------------------------------- navigation
    def _navigate(self, screen: Optional[str]) -> None:
        if not screen:
            return
        navigate = getattr(self._app, "navigate_for_tour", None)
        if callable(navigate):
            navigate(screen)
            return
        fallback = getattr(self._app, "_navigate_to_target", None)
        if callable(fallback):
            fallback(screen)
