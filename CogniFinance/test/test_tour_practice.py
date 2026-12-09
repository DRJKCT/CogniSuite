"""
test_tour_practice.py -- the practice ledger behind the onboarding tour.

This is the spike that decided the tour's data design, kept as a
regression net. The contract:

    The tour's hands-on steps write to a throwaway, seeded ledger.
    The books the user unlocked are only ever read.

If any of these tests fail, the tour must not ship: it would be able to
touch real financial data.
"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt6")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from datetime import datetime
from decimal import Decimal

from PyQt6.QtWidgets import QApplication

import config
from ledger import GeneralLedger
import tour_practice

DEK = "cd" * 32


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def make_real_ledger(tmp_path):
    """A real, encrypted ledger standing in for the user's books."""
    gl = GeneralLedger(str(tmp_path / "real.db"), DEK)
    ok, msg = gl.set_base_currency("CAD")
    assert ok, msg
    for name, kind in (
        ("Chequing", "Asset"),
        ("Savings", "Asset"),
        ("Visa", "Liability"),
        ("Dining", "Expense"),
        ("Rent", "Expense"),
        ("Salary", "Revenue"),
    ):
        if name in gl.accounts:
            continue
        ok, msg = gl.create_account(name, kind)
        assert ok, msg
    ok, msg = gl.post_simple_transaction("2026-11-02", "Real rent", "Chequing", "Rent", "1200.00")
    assert ok, msg
    return gl


def tx_signature(gl):
    """Every transaction, as comparable plain data."""
    return sorted(
        (t.date, t.description, str(sum((line.cr for line in t.lines), Decimal("0"))))
        for t in gl.transactions
    )


def test_quick_add_lands_in_the_practice_ledger_only(app, tmp_path):
    from simple_home_tab import SimpleHomeTab

    real = make_real_ledger(tmp_path)
    home = SimpleHomeTab(real, now_fn=lambda: datetime(2026, 11, 15, 9, 0))

    real_before = tx_signature(real)
    real_file_before = os.stat(real.db_path)

    with tour_practice.PracticeSession(DEK, base_dir=str(tmp_path / "practice")) as session:
        session.swap_in({"home": home})
        assert home.ledger is session.ledger
        assert home.quick_add.ledger is session.ledger

        home.refresh()
        practice_descriptions = [t.description for t in session.ledger.transactions]
        assert "Real rent" not in practice_descriptions, "the practice ledger saw the real book"
        assert practice_descriptions, "the practice ledger was not seeded"

        body = home.quick_add
        body.payee_edit.setText("Corner Cafe")
        body.category_combo.setCurrentIndex(body.category_combo.findData("Groceries"))
        body.amount_edit.setText("4.50")
        body.account_combo.setCurrentIndex(body.account_combo.findData("Chequing"))
        body._on_add()

        assert body.status_label.text().startswith("Added Corner Cafe")
        assert "Corner Cafe" in [t.description for t in session.ledger.transactions]
        assert "Corner Cafe" not in [t.description for t in real.transactions]

    # The real book is the same file, and has the same entries.
    assert tx_signature(real) == real_before
    real_file_after = os.stat(real.db_path)
    assert (real_file_after.st_size, real_file_after.st_mtime_ns) == (
        real_file_before.st_size, real_file_before.st_mtime_ns
    )

    # And the screens are back on the real ledger, reading real data.
    assert home.ledger is real
    home.refresh()


def test_every_simple_screen_swaps_and_restores(app, tmp_path):
    real = make_real_ledger(tmp_path)

    from simple_home_tab import SimpleHomeTab
    from simple_investments_tab import SimpleInvestmentsTab
    from simple_money_tab import SimpleMoneyTab
    from simple_plans_tab import SimplePlansTab
    from simple_reports_tab import SimpleReportsTab
    from simple_sync_tab import SimpleSyncTab
    from simple_tax_tab import SimpleTaxTab

    now = lambda: datetime(2026, 11, 15, 9, 0)  # noqa: E731
    screens = {
        "home": SimpleHomeTab(real, now_fn=now),
        "money": SimpleMoneyTab(real, import_actions={}, now_fn=now),
        "plans": SimplePlansTab(real, now_fn=now),
        "reports": SimpleReportsTab(real, now_fn=now),
        "investments": SimpleInvestmentsTab(real),
        "taxes": SimpleTaxTab(real),
        "sync": SimpleSyncTab(real),
    }

    with tour_practice.PracticeSession(DEK, base_dir=str(tmp_path / "practice")) as session:
        session.swap_in(screens)
        for name, screen in screens.items():
            assert not tour_practice.objects_referencing(screen, real), (
                f"{name} still points at the real ledger after the swap")
            for attr in tour_practice.LEDGER_ATTRS[name]:
                assert getattr(screen, attr) is session.ledger, f"{name}.{attr} was not swapped"
            screen.refresh()

    for name in screens:
        screen = screens[name]
        for attr in tour_practice.LEDGER_ATTRS[name]:
            assert getattr(screen, attr) is real, f"{name}.{attr} was not restored"
        screen.refresh()


def test_an_unknown_screen_is_refused_rather_than_silently_skipped(app, tmp_path):
    with tour_practice.PracticeSession(DEK, base_dir=str(tmp_path / "practice")) as session:
        with pytest.raises(ValueError):
            session.swap_in({"dashboard": object()})


def test_the_practice_ledger_has_the_data_every_step_needs(app, tmp_path):
    """Plans and Reports must have something to show: envelopes, and one
    envelope already overspent so the 'Cover it' step is real."""
    from datetime import date

    import budget_summary

    with tour_practice.PracticeSession(DEK, base_dir=str(tmp_path / "practice")) as session:
        gl = session.ledger
        names = {envelope["category_name"] for envelope in gl.get_budget_envelopes()}
        assert {"Groceries", "Dining", "Transport"} <= names

        summary = budget_summary.summarize(gl, date.today().strftime("%Y-%m"))
        assert summary.overspent, "the Cover it step needs an overspent envelope"
        assert summary.left_to_assign > 0, "the plan must not start over-assigned"

        # The guided entry adds "Corner Cafe". The seed must not already
        # contain it, or the next step highlights the wrong row.
        descriptions = [t.description for t in gl.transactions]
        assert "Corner Cafe" not in descriptions


def test_a_practice_write_leaves_the_real_state_dirs_alone(app, tmp_path):
    real = make_real_ledger(tmp_path)
    dirs = [config.SECURITY_DIR, config.BACKUP_DIR]

    def snapshot():
        found = []
        for folder in dirs:
            folder = str(folder)
            if not os.path.isdir(folder):
                continue
            for name in sorted(os.listdir(folder)):
                path = os.path.join(folder, name)
                found.append((path, os.path.getsize(path), os.path.getmtime(path)))
        return found

    before = snapshot()
    with tour_practice.PracticeSession(DEK, base_dir=str(tmp_path / "practice")) as session:
        ok, msg = session.ledger.post_simple_transaction(
            "2026-11-16", "Practice coffee", "Chequing", "Dining", "3.25"
        )
        assert ok, msg
    assert snapshot() == before
