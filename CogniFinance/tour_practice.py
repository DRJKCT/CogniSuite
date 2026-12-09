"""
tour_practice.py ver 0.1
For CogniFinance ver 0.9.73

The throwaway ledger the onboarding tour writes to.

WHY THIS EXISTS
===============
The tour's most instructive steps ("add a transaction", "assign money")
are writes. Performing them on the user's real books would put demo rows
into an append-only, audited ledger. So the tour runs those screens
against a seeded practice ledger in a temp folder: every interaction is
real, and the real books are only ever read.

WHAT IT TOUCHES
===============
Only the Simple screens listed in ``LEDGER_ATTRS`` are re-pointed, and
only for the duration of the session. BudgetApp.gl, the Pro screens and
every background job (auto-backup, integrity audit, sync server, price
fetch) keep using the real ledger, so a tour can never cause a backup
of -- or a write to -- real data.

The practice database is encrypted with a fresh random key that exists
only in memory for the session. The user's key is never reused, and the
file is deleted when the session closes.
"""
import logging
import os
import shutil
import tempfile
from datetime import date, timedelta

import config
from ledger import GeneralLedger

logger = logging.getLogger(__name__)

#: Screen name -> the attribute(s) holding its ledger.
#: A screen missing from here is refused rather than silently ignored,
#: so a renamed constructor cannot leave one screen on the real books.
LEDGER_ATTRS = {
    # Simple screens.
    "home": ("ledger",),
    "money": ("ledger",),
    "plans": ("gl",),
    "reports": ("gl",),
    "investments": ("gl", "ledger"),
    "taxes": ("gl", "ledger"),
    "sync": ("gl",),
    # Pro screens.
    "overview": ("ledger",),
    "reconciliation": ("gl",),
    "transactions": ("gl",),
    "add_edit": ("gl",),
    "budgets": ("gl",),
    "recurring": ("gl",),
    "pro_investments": ("gl",),
    "charts": ("ledger",),
    "pro_reports": ("gl",),
    "accounts": ("ledger",),
    "balance_sheet": ("ledger",),
    "category_rules": ("gl",),
    "pro_taxes": ("gl",),
    "mobile_sync": ("gl",),
}

_PRACTICE_PREFIX = "cognifinance-tour-"
_PRACTICE_DB = "practice_ledger.db"
_STALE_AFTER_SECONDS = 24 * 60 * 60


def default_base_dir() -> str:
    """Where practice sessions live when the caller names no folder.

    Under the app's own state folder, not the system temp folder: that
    folder already carries the app's restricted permissions, and it is on
    the same volume as everything else the app writes.
    """
    return os.path.join(str(config.STATE_DIR), "Practice")


def new_dek_hex() -> str:
    """A fresh 256-bit key for the practice database (never the user's)."""
    return os.urandom(32).hex()


def _iter_objects(root):
    """Every Qt object at or below ``root`` (the root itself first)."""
    yield root
    find = getattr(root, "findChildren", None)
    if not callable(find):
        return
    try:
        from PyQt6.QtCore import QObject
        children = find(QObject)
    except Exception:
        return
    for child in children:
        yield child


def objects_referencing(root, ledger):
    """Every (object, attribute) under ``root`` that still holds ``ledger``.

    The tour uses this as a fail-closed check after swapping: if any widget
    in the tree still points at the real books, the tour refuses to run.
    """
    found = []
    for obj in _iter_objects(root):
        for attr in ("ledger", "gl"):
            try:
                value = getattr(obj, attr)
            except Exception:
                continue
            if value is ledger:
                found.append((obj, attr))
    return found


class PracticeSession:
    """A seeded practice ledger plus the swap that points screens at it.

    Usage::

        with PracticeSession() as session:
            session.swap_in({"home": home_tab, ...})
            ...
        # screens are back on the real ledger; the temp DB is gone
    """

    def __init__(self, dek_hex: str = None, seed=None, base_dir: str = None):
        self._dek_hex = dek_hex or new_dek_hex()
        self._seed = seed or seed_demo_data
        self._base_dir = base_dir or default_base_dir()
        self._tmp = None
        self.ledger = None
        self._saved = []          # (screen, attr, original)
        self._swapped = False

    # ------------------------------------------------------------- lifecycle
    def start(self):
        if self.ledger is not None:
            return self
        os.makedirs(self._base_dir, exist_ok=True)
        self._tmp = tempfile.mkdtemp(prefix=_PRACTICE_PREFIX, dir=self._base_dir)
        path = os.path.join(self._tmp, _PRACTICE_DB)
        try:
            self.ledger = GeneralLedger(path, self._dek_hex)
            self._seed(self.ledger)
        except Exception:
            self._discard()
            raise
        return self

    def close(self):
        self.swap_out()
        if self.ledger is not None:
            try:
                self.ledger.close()
            except Exception:
                logger.warning("Practice ledger could not be closed cleanly", exc_info=True)
            self.ledger = None
        self._discard()

    def __enter__(self):
        return self.start()

    def __exit__(self, _exc_type, _exc, _tb):
        self.close()
        return False

    # ------------------------------------------------------------------ swap
    def swap_in(self, screens):
        """Point the given screens -- and everything inside them -- at the practice ledger.

        ``screens`` maps a name from LEDGER_ATTRS to its widget. Nested
        widgets keep their own ledger reference (QuickAddBody is the one that
        first bit us), so the whole object tree is walked, not just the tab.
        An unknown screen name, or a tree that still points at the real
        ledger afterwards, is an error: the swap fails closed.
        """
        unknown = sorted(set(screens) - set(LEDGER_ATTRS))
        if unknown:
            raise ValueError("Unknown screen(s): " + ", ".join(unknown))
        if self.ledger is None:
            raise RuntimeError("start() must run before swap_in()")
        if self._swapped:
            raise RuntimeError("swap_in() was already called on this session")

        real = None
        for name, screen in screens.items():
            for attr in LEDGER_ATTRS[name]:
                value = getattr(screen, attr, None)
                if value is not None:
                    real = value
                    break
            if real is not None:
                break
        if real is None:
            raise RuntimeError("No ledger reference found on any Simple screen")
        self._real = real

        for name, screen in screens.items():
            swapped = 0
            for obj in _iter_objects(screen):
                for attr in ("ledger", "gl"):
                    try:
                        value = getattr(obj, attr)
                    except Exception:
                        continue
                    if value is real:
                        self._saved.append((obj, attr, value))
                        setattr(obj, attr, self.ledger)
                        swapped += 1
            if swapped == 0:
                raise RuntimeError(f"No ledger reference found on the {name!r} screen")
        self._swapped = True

        leftovers = [(obj, attr) for screen in screens.values()
                     for obj, attr in objects_referencing(screen, real)]
        if leftovers:
            self.swap_out()
            raise RuntimeError(
                f"{len(leftovers)} widget(s) still hold the real ledger after the swap; "
                "the tour will not run.")

        for name, screen in screens.items():
            try:
                if callable(getattr(screen, "refresh", None)):
                    screen.refresh()
            except Exception as error:
                self.swap_out()
                raise RuntimeError(
                    f"Could not switch the {name!r} screen to the practice ledger: {error}"
                ) from error

    def swap_out(self):
        """Put every screen back on the ledger it was using before."""
        screens = list({id(screen): screen for screen, _a, _o in self._saved}.values())
        for screen, attr, original in reversed(self._saved):
            setattr(screen, attr, original)
        self._saved.clear()
        self._swapped = False
        for screen in screens:
            try:
                if callable(getattr(screen, "refresh", None)):
                    screen.refresh()
            except Exception:
                # Restoring must not be derailed by one screen's redraw.
                logger.warning("Screen could not refresh after the practice swap", exc_info=True)

    # ----------------------------------------------------------------- cleanup
    def _discard(self):
        if self._tmp and os.path.isdir(self._tmp):
            shutil.rmtree(self._tmp, ignore_errors=True)
        self._tmp = None


def sweep_stale_sessions(base_dir: str = None, now=None, max_age_seconds: int = _STALE_AFTER_SECONDS):
    """Delete practice folders left behind by a crash.

    Called once at tour startup. Only folders older than ``max_age_seconds``
    are touched, so a run in another process is never disturbed.
    """
    folder = base_dir or default_base_dir()
    try:
        entries = os.listdir(folder)
    except OSError:
        return 0
    import time
    cutoff = (now or time.time()) - max_age_seconds
    removed = 0
    for name in entries:
        if not name.startswith(_PRACTICE_PREFIX):
            continue
        path = os.path.join(folder, name)
        try:
            if os.path.isdir(path) and os.path.getmtime(path) < cutoff:
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
        except OSError:
            logger.warning("Could not sweep stale practice folder %s", path, exc_info=True)
    return removed


# --------------------------------------------------------------------- seed
#: The demo chart of accounts. The ledger already creates a small default
#: chart (Checking Account, Groceries, Salary Income, ...), so this adds
#: only what is missing and never fights the defaults.
DEMO_ACCOUNTS = (
    ("Chequing", "Asset"),
    ("Savings", "Asset"),
    ("Visa", "Liability"),
    ("Rent", "Expense"),
    ("Dining", "Expense"),
    ("Transport", "Expense"),
    ("Salary", "Revenue"),
)


def _ensure_account(gl: GeneralLedger, name: str, kind: str) -> None:
    if name in gl.accounts:
        return
    ok, message = gl.create_account(name, kind)
    if not ok:
        raise RuntimeError(f"Practice seed could not create {name}: {message}")


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _this_month(day: date, days_ago: int) -> date:
    """A date ``days_ago`` back, clamped into ``day``'s month so a month-end
    run does not put "this month" spending into last month."""
    candidate = day - timedelta(days=days_ago)
    if (candidate.year, candidate.month) != (day.year, day.month):
        return _month_start(day)
    return candidate


def seed_demo_data(gl: GeneralLedger, today: date = None) -> None:
    """Fill a fresh practice ledger with believable, deterministic data.

    Dates are relative to ``today`` so the Home and Money screens always
    have something in "this month" and something in last month.
    """
    today = today or date.today()

    ok, message = gl.set_base_currency("CAD")
    if not ok:
        raise RuntimeError(f"Practice seed could not set currency: {message}")

    for name, kind in DEMO_ACCOUNTS:
        _ensure_account(gl, name, kind)

    def post(when: date, description: str, credit: str, debit: str, amount: str):
        ok, message = gl.post_simple_transaction(
            when.isoformat(), description, credit, debit, amount)
        if not ok:
            raise RuntimeError(f"Practice seed could not post {description!r}: {message}")

    # This month.
    first = _month_start(today)
    post(first, "Paycheque", "Salary", "Chequing", "3200.00")
    post(_this_month(today, 1), "Rent", "Chequing", "Rent", "1200.00")
    post(_this_month(today, 2), "Costco run", "Visa", "Groceries", "250.00")
    post(_this_month(today, 3), "FreshCo", "Chequing", "Groceries", "87.32")
    post(_this_month(today, 5), "Bean There", "Chequing", "Dining", "4.50")
    post(_this_month(today, 6), "Metro pass", "Visa", "Transport", "128.00")
    post(_this_month(today, 8), "Loblaws", "Visa", "Groceries", "54.19")

    # Last month, so period filters and month arrows have somewhere to go.
    last_month = first - timedelta(days=1)
    post(last_month.replace(day=1), "Paycheque", "Salary", "Chequing", "3200.00")
    post(last_month.replace(day=3), "Rent", "Chequing", "Rent", "1200.00")
    post(last_month.replace(day=9), "Costco", "Visa", "Groceries", "212.44")
    post(last_month.replace(day=14), "Dinner out", "Chequing", "Dining", "76.80")

    # Envelopes: a real month for Plans, with Groceries deliberately
    # overspent so the tour's "Cover it" step has something to do.
    month = today.strftime("%Y-%m")
    for category, linked, policy in (
        ("Groceries", "Groceries", "carry_forward"),
        ("Dining", "Dining", "reset_monthly"),
        ("Transport", "Transport", "reset_monthly"),
    ):
        ok, message = gl.upsert_budget_envelope(category, linked, policy, True)
        if not ok:
            raise RuntimeError(f"Practice seed could not create the {category} envelope: {message}")
    for category, amount in (("Groceries", "300"), ("Dining", "100"), ("Transport", "150")):
        ok, message = gl.assign_to_envelope(month, category, amount)
        if not ok:
            raise RuntimeError(f"Practice seed could not fund {category}: {message}")
