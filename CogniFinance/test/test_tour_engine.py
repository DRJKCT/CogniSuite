"""
test_tour_engine.py -- the tour's cursor and its saved progress.

No Qt here: the engine is a pure state machine over an ordered list of
steps, plus a small progress store. The UI layer (overlay, runner) is
tested separately.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import tour_engine as E


def make_tour():
    return E.Tour(
        id="core",
        label="2-minute tour",
        steps=(
            E.Step(id="one", screen="Simple Home", title="One", body="First"),
            E.Step(id="two", screen="Simple Money", title="Two", body="Second"),
            E.Step(id="three", screen="Plans", title="Three", body="Third"),
        ),
    )


def test_a_fresh_profile_is_offered_once():
    store = E.MemoryProgress()
    progress = store.load()
    assert E.should_offer(progress) is True

    E.mark_offered(store)
    assert E.should_offer(store.load()) is False

    # And the choice survives a reload of the same stored data.
    again = E.MemoryProgress(store.load())
    assert E.should_offer(again.load()) is False


def test_corrupt_progress_falls_back_to_defaults():
    store = E.MemoryProgress({"offered": "yes", "core_completed": 1,
                              "resume": {"tour": "nonsense", "step": 7}})
    progress = store.load()
    assert progress["offered"] is False
    assert progress["core_completed"] is False
    assert progress["resume"] is None


def test_a_known_resume_point_is_restored():
    store = E.MemoryProgress()
    E.note_started(store, "core", "two")
    progress = store.load()
    assert E.resume_step(progress, "core") == "two"
    # A resume point from another tour does not leak across.
    assert E.resume_step(progress, "full") is None

    state = E.TourState(make_tour(), step_id="two")
    assert state.step.id == "two"
    assert state.index == 1


def test_an_unknown_resume_step_starts_from_the_beginning():
    state = E.TourState(make_tour(), step_id="gone")
    assert state.index == 0


def test_finishing_clears_the_resume_point():
    store = E.MemoryProgress()
    E.note_started(store, "core", "three")
    E.note_finished(store, "core")
    progress = store.load()
    assert progress["core_completed"] is True
    assert progress["resume"] is None
    assert E.resume_step(progress, "core") is None


def test_finishing_does_not_clear_another_tours_resume_point():
    store = E.MemoryProgress()
    E.note_started(store, "full", "two")
    E.note_finished(store, "core")
    assert E.resume_step(store.load(), "full") == "two"


def test_the_cursor_walks_forward_and_back_within_the_tour():
    state = E.TourState(make_tour())
    assert state.step.id == "one"
    assert state.back() is False          # already at the beginning

    assert state.advance() is True
    assert state.step.id == "two"
    assert state.back() is True
    assert state.step.id == "one"


def test_advancing_past_the_last_step_finishes_the_tour():
    state = E.TourState(make_tour())
    assert state.advance() is True        # one -> two
    assert state.advance() is True        # two -> three
    assert state.advance() is False       # three -> done
    assert state.finished is True
    assert state.step is None


def test_reaching_the_last_step_is_not_finished():
    state = E.TourState(make_tour(), step_id="three")
    assert state.finished is False
    assert state.step.id == "three"
