"""
tour_engine.py ver 0.1
For CogniFinance ver 0.9.73

The onboarding tour's brain: an ordered list of steps, a cursor over
them, and the small amount of progress that has to survive a restart.

Deliberately free of Qt and of the ledger. The runner in tour_runner.py
owns the widgets, the signals and the waiting; this module only answers
"which step is next" and "where were we last time".
"""
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

SECTION = "onboarding"
PROGRESS_VERSION = 1

TOUR_CORE = "core"
TOUR_FULL = "full"


# --------------------------------------------------------------------- model
@dataclass(frozen=True)
class Beat:
    """One prompt inside a step, optionally waiting for the user to act.

    ``signal`` is (emitter getter, signal name): the runner connects to
    ``getattr(getter(app), name)`` and advances when it fires, provided
    ``check(app)`` (when given) is true.
    """
    prompt: str
    target: Optional[Callable] = None
    signal: Optional[Tuple[Callable, str]] = None
    check: Optional[Callable] = None
    poll: Optional[Callable] = None
    warning: Optional[Callable] = None
    hint: str = ""


@dataclass(frozen=True)
class Step:
    id: str
    title: str
    body: str
    screen: Optional[str] = None          # a shell screen name; None = stay put
    target: Optional[Callable] = None     # app -> QWidget
    signal: Optional[Tuple[Callable, str]] = None
    check: Optional[Callable] = None
    poll: Optional[Callable] = None
    warning: Optional[Callable] = None
    hint: str = ""
    beats: Tuple[Beat, ...] = field(default_factory=tuple)
    next_label: str = "Next"
    is_finale: bool = False

    def all_beats(self) -> Tuple[Beat, ...]:
        if self.beats:
            return self.beats
        return (Beat(prompt=self.body, target=self.target, signal=self.signal,
                     check=self.check, poll=self.poll, warning=self.warning,
                     hint=self.hint),)

@dataclass(frozen=True)
class Tour:
    id: str
    label: str
    steps: Tuple[Step, ...]

    def index_of(self, step_id: Optional[str]) -> Optional[int]:
        for index, step in enumerate(self.steps):
            if step.id == step_id:
                return index
        return None


class TourState:
    """A cursor over a tour. Pure Python: no Qt, no I/O."""

    def __init__(self, tour: Tour, step_id: Optional[str] = None):
        self.tour = tour
        index = tour.index_of(step_id) if step_id else None
        self.index = 0 if index is None else index

    @property
    def step(self) -> Optional[Step]:
        if 0 <= self.index < len(self.tour.steps):
            return self.tour.steps[self.index]
        return None

    @property
    def finished(self) -> bool:
        return self.index >= len(self.tour.steps)

    @property
    def number(self) -> int:
        """1-based position, for 'Step 3 of 12'."""
        return min(self.index + 1, len(self.tour.steps))

    @property
    def total(self) -> int:
        return len(self.tour.steps)

    def advance(self) -> bool:
        """Move to the next step. False means the tour just finished."""
        if self.index >= len(self.tour.steps) - 1:
            self.index = len(self.tour.steps)
            return False
        self.index += 1
        return True

    def back(self) -> bool:
        """Move to the previous step. False means there is nowhere to go."""
        if self.finished:
            self.index = len(self.tour.steps) - 1
            return True
        if self.index == 0:
            return False
        self.index -= 1
        return True


# ------------------------------------------------------------------ progress
def default_progress() -> Dict:
    return {
        "version": PROGRESS_VERSION,
        "offered": False,
        "core_completed": False,
        "full_completed": False,
        "resume": None,
    }


def normalise(raw) -> Dict:
    """Whatever is on disk, in the shape the app expects.

    A wrong type is ignored rather than coerced: a corrupt config must
    never make the tour claim it was already completed.
    """
    progress = default_progress()
    if not isinstance(raw, dict):
        return progress
    for key, value in raw.items():
        if isinstance(value, bool) and (key == "offered"
                                        or key.endswith("_completed")
                                        or key.endswith("_visited")):
            progress[key] = value
    resume = raw.get("resume")
    if (isinstance(resume, dict)
            and isinstance(resume.get("tour"), str) and resume["tour"]
            and isinstance(resume.get("step"), str) and resume["step"]):
        progress["resume"] = {"tour": resume["tour"], "step": resume["step"]}
    return progress


class ProgressStore:
    def load(self) -> Dict:
        raise NotImplementedError

    def save(self, progress: Dict) -> None:
        raise NotImplementedError


class MemoryProgress(ProgressStore):
    """In-memory store for tests and for a run that must not persist."""

    def __init__(self, data: Optional[Dict] = None):
        self.data = dict(data) if data else {}

    def load(self) -> Dict:
        return normalise(self.data)

    def save(self, progress: Dict) -> None:
        self.data = dict(progress)


class UiConfigProgress(ProgressStore):
    """The real store: one section of ui_config.json, merged on write so
    theme, window size and the app's other settings are never disturbed."""

    def load(self) -> Dict:
        import ui_config
        return normalise(ui_config.load_section(SECTION))

    def save(self, progress: Dict) -> None:
        import ui_config
        ui_config.update_section(SECTION, progress)


def should_offer(progress: Dict) -> bool:
    return not progress.get("offered", False)


def mark_offered(store: ProgressStore) -> None:
    progress = store.load()
    progress["offered"] = True
    store.save(progress)


def note_started(store: ProgressStore, tour_id: str, step_id: str) -> None:
    progress = store.load()
    progress["resume"] = {"tour": tour_id, "step": step_id}
    store.save(progress)


def note_finished(store: ProgressStore, tour_id: str) -> None:
    progress = store.load()
    progress[f"{tour_id}_completed"] = True
    resume = progress.get("resume")
    if isinstance(resume, dict) and resume.get("tour") == tour_id:
        progress["resume"] = None
    store.save(progress)


def resume_step(progress: Dict, tour_id: str) -> Optional[str]:
    resume = progress.get("resume")
    if isinstance(resume, dict) and resume.get("tour") == tour_id:
        return resume.get("step")
    return None


def tour_label(tours: Dict[str, Tour], tour_id: str) -> str:
    tour = tours.get(tour_id)
    return tour.label if tour else tour_id
