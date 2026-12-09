"""
test_tour_pro.py -- the Pro tour family and its checklist.

The Simple tests deliberately iterate `TOURS` and assume the seven Simple
screens; the Pro family lives in `PRO_TOURS` so those tests keep their meaning.
These tests check the Pro structure, the swap table and the checklist states.
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import shell_config
import tour_practice
import tour_pro


def test_fourteen_pro_tours_in_sidebar_order():
    expected = shell_config.PRO_TABS[:14]
    assert [tour_pro.SCREENS[slug] for slug in tour_pro.PRO_SLUGS] == expected
    assert len(tour_pro.PRO_TOURS) == 14
    for slug in tour_pro.PRO_SLUGS:
        tour = tour_pro.PRO_TOURS[f"pro_{slug}"]
        assert tour.label == tour_pro.SCREENS[slug]


def test_every_pro_tour_ends_in_a_targeted_finale():
    for tour in tour_pro.PRO_TOURS.values():
        assert tour.steps[-1].is_finale
        assert tour.steps[-1].next_label == "Back to tutorials"
        assert sum(1 for step in tour.steps if step.is_finale) == 1
        for step in tour.steps:
            assert step.target is not None, f"{tour.id}/{step.id} has no target"
            assert step.screen in shell_config.PRO_TABS[:14]
            assert step.title.strip() and step.body.strip()


def test_the_overview_focus_names_every_import_format():
    """The overview step pointed at the import buttons without naming formats.

    That focus step is the only Pro tour text that mentions importing, so it
    has to name the bank feed (OFX/QFX) alongside the PDF and CSV routes.
    """
    step = next(s for s in tour_pro.PRO_TOURS["pro_overview"].steps
                if s.id == "pro_overview_focus")
    body = step.body.lower()
    assert "ofx" in body and "qfx" in body, step.body
    assert "pdf" in body and "csv" in body, step.body


def test_step_ids_are_unique_across_the_family():
    ids = [step.id for tour in tour_pro.PRO_TOURS.values() for step in tour.steps]
    assert len(ids) == len(set(ids))


def test_the_swap_table_covers_the_fourteen_pro_screens():
    pro_keys = {"overview", "reconciliation", "transactions", "add_edit",
                "budgets", "recurring", "pro_investments", "charts",
                "pro_reports", "accounts", "balance_sheet", "category_rules",
                "pro_taxes", "mobile_sync"}
    assert pro_keys <= set(tour_practice.LEDGER_ATTRS)


def test_the_checklist_reports_done_visited_and_to_do():
    pytest.importorskip("PyQt6")
    from PyQt6.QtWidgets import QApplication

    from tour_checklist import ProTutorialChecklist

    app = QApplication.instance() or QApplication([])
    order = [("overview", "Overview", "pro_overview"),
             ("charts", "Charts", "pro_charts"),
             ("budgets", "Budgets", "pro_budgets")]
    dialog = ProTutorialChecklist(None, order)
    dialog.refresh_progress({"pro_overview_completed": True,
                             "pro_charts_visited": True})

    assert "done" in dialog.list.item(0).text()
    assert "visited" in dialog.list.item(1).text()
    assert "to do" in dialog.list.item(2).text()
    assert dialog.summary.text() == "1 of 3 done"

    chosen = []
    dialog.tour_chosen.connect(chosen.append)
    dialog.list.setCurrentRow(2)
    dialog._start()
    assert chosen == ["pro_budgets"]
