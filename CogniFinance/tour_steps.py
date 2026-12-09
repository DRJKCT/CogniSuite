"""
tour_steps.py ver 0.1
For CogniFinance ver 0.9.73

What the two tours say, and which control each step points at.

A step's ``target`` is a function of the running BudgetApp, so a widget
that moves or is renamed is caught by test_tour_steps.py rather than
pointing at nothing in front of a user. Steps resolve defensively: if a
previous step was skipped, the target falls back to a sensible container
instead of failing.
"""
from decimal import Decimal
from typing import Optional

import tour_engine as E
from simple_inputs import parse_amount


# --------------------------------------------------------------- locators
def _home(app):
    return app.tab_simple_home


def _money(app):
    return app.tab_simple_money


def _plans(app):
    return app.tab_simple_plans


def _reports(app):
    return app.tab_simple_reports


def _investments(app):
    return app.tab_simple_investments


def _taxes(app):
    return app.tab_simple_taxes


def _sync(app):
    return app.tab_simple_sync


def _transaction_row(app, description: str):
    """The row for one transaction, or the list itself if it is not there."""
    tab = _money(app)
    transaction = next(
        (t for t in tab.ledger.transactions if t.description == description), None)
    if transaction is not None:
        for index in range(tab.rows_layout.count()):
            widget = tab.rows_layout.itemAt(index).widget()
            if widget is not None and getattr(widget, "tx_id", None) == transaction.id:
                return widget
    return tab.rows_host


def _assigned(app, category):
    import budget_summary
    from datetime import date
    summary = budget_summary.summarize(
        _plans(app).gl, date.today().strftime("%Y-%m"))
    envelope = next((e for e in summary.envelopes if e.category == category), None)
    return envelope.assigned if envelope is not None else None


def _assign_ok(app) -> bool:
    # The seed funds Dining with 100; this step adds 50.
    return _assigned(app, "Dining") == Decimal("150")


def _assign_warning(app) -> str:
    return "Choose Dining and assign 50 \u2014 that is what this step teaches."


def _cover_button(app):
    """The 'Cover it' button on an overspent envelope, else the envelope list."""
    tab = _plans(app)
    for index in range(tab.cards_layout.count()):
        card = tab.cards_layout.itemAt(index).widget()
        if card is None:
            continue
        for child in card.findChildren(type(tab.prev_button)):
            if child.text() == "Cover it":
                return child
    return tab.cards_host


def _sync_log(app):
    return _sync(app).log_card


def _check_search(app) -> bool:
    return "corner" in _money(app).search_edit.text().strip().lower()


def _check_reports_balance_sheet(app) -> bool:
    combo = _reports(app).report_type_combo
    return combo.currentData() == "balance_sheet"


def _check_reports_pie(app) -> bool:
    return _reports(app).chart_type_combo.currentData() == "expense_pie"


def _check_crypto(app) -> bool:
    return _investments(app).btn_crypto.isChecked()


def _check_tax_details(app) -> bool:
    return bool(_taxes(app)._details_expanded)


def _check_sync_log(app) -> bool:
    return _sync(app).sync_log.isVisible()


def _check_last_month(app) -> bool:
    return _money(app).period_combo.currentData() == "last_month"


def _check_one_account(app) -> bool:
    return bool(_money(app).account_combo.currentData())


def _check_compare(app) -> bool:
    return _reports(app).report_compare_checkbox.isChecked()


# ------------------------------------------------- guided entry predicates
# Each gated beat compares semantic state, never rendered label text. The
# warning is separate from the gate: a prefix of the expected value is fine
# while typing, and only a value that cannot become it warns.
def _payee_ok(app) -> bool:
    return _home(app).quick_add.payee_edit.text().strip().lower() == "corner cafe"


def _payee_warning(app) -> str:
    value = _home(app).quick_add.payee_edit.text().strip().lower()
    if not value or "corner cafe".startswith(value):
        return ""
    return "Type \u201cCorner Cafe\u201d \u2014 this tour uses practice data."


def _category_ok(app) -> bool:
    return _home(app).quick_add.category_combo.currentData() == "Groceries"


def _category_warning(app) -> str:
    data = _home(app).quick_add.category_combo.currentData()
    if data in (None, "Groceries"):
        return ""
    return "Choose \u201cGroceries\u201d for this practice transaction."


def _amount_ok(app) -> bool:
    try:
        return parse_amount(_home(app).quick_add.amount_edit.text()) == Decimal("4.50")
    except ValueError:
        return False


def _amount_warning(app) -> str:
    text = (_home(app).quick_add.amount_edit.text().strip()
            .replace(",", "").replace("$", ""))
    if not text or "4.50".startswith(text):
        return ""
    return "Enter 4.50 for this practice transaction."


def _account_ok(app) -> bool:
    return _home(app).quick_add.account_combo.currentData() == "Chequing"


def _account_warning(app) -> str:
    data = _home(app).quick_add.account_combo.currentData()
    if data in (None, "Chequing"):
        return ""
    return "Choose \u201cChequing\u201d \u2014 this practice entry is paid from Chequing."


def _added_ok(app) -> bool:
    """The entry actually posted, and it is the one the tour taught."""
    gl = _home(app).ledger
    transaction = next(
        (t for t in gl.transactions if t.description == "Corner Cafe"), None)
    if transaction is None:
        return False
    return any(line.account_name == "Chequing" and line.cr == Decimal("4.50")
               for line in transaction.lines)


def _added_warning(app) -> str:
    return ("That posted a different entry. Add one as shown: Corner Cafe, "
            "Groceries, 4.50, from Chequing.")


# ------------------------------------------------------------------- core
CORE_STEPS = (
    E.Step(
        id="home.overview",
        title="This is your month",
        body="Everything here is read from your books: what you spent, "
             "what you have, and what is left in your envelopes.",
        screen="Simple Home",
        target=lambda app: _home(app).spending_card,
    ),
    E.Step(
        id="home.add",
        title="Add a transaction",
        body="Add a coffee. Each field is highlighted in turn.",
        screen="Simple Home",
        target=lambda app: _home(app).quick_add,
        beats=(
            E.Beat(
                prompt="Who was it with? Type \u201cCorner Cafe\u201d.",
                target=lambda app: _home(app).quick_add.payee_edit,
                poll=_payee_ok,
                warning=_payee_warning,
            ),
            E.Beat(
                prompt="What was it for? Choose \u201cGroceries\u201d. The same list "
                       "covers income and transfers between accounts.",
                target=lambda app: _home(app).quick_add.category_combo,
                poll=_category_ok,
                warning=_category_warning,
            ),
            E.Beat(
                prompt="How much? Type 4.50.",
                target=lambda app: _home(app).quick_add.amount_edit,
                poll=_amount_ok,
                warning=_amount_warning,
            ),
            E.Beat(
                prompt="Which account paid? It should read Chequing \u2014 change it "
                       "back if you picked another, then press Next.",
                target=lambda app: _home(app).quick_add.account_combo,
                poll=_account_ok,
                warning=_account_warning,
            ),
            E.Beat(
                prompt="This line says what Add will record. Press Next.",
                target=lambda app: _home(app).quick_add.disclosure_label,
            ),
            E.Beat(
                prompt="Press Add. The entry appears in Recent activity, and this "
                       "month's total moves.",
                target=lambda app: _home(app).quick_add.add_button,
                signal=(lambda app: _home(app).quick_add, "data_modified"),
                check=_added_ok,
                warning=_added_warning,
            ),
        ),
        hint="Fill the highlighted field, then take the next one.",
    ),
    E.Step(
        id="money.search",
        title="Find it again",
        body="Type \u201ccorner\u201d in Search. The list narrows as you type.",
        screen="Simple Money",
        target=lambda app: _money(app).search_edit,
        signal=(lambda app: _money(app).search_edit, "textChanged"),
        check=_check_search,
        hint="The Search box is at the top of the transaction list.",
    ),
    E.Step(
        id="money.edit",
        title="Correct a transaction",
        body="Open that row, change its Category to Dining, and press "
             "Save changes. The original stays in your audit trail.",
        screen="Simple Money",
        target=lambda app: _transaction_row(app, "Corner Cafe"),
        signal=(lambda app: _money(app), "data_modified"),
        hint="Click the highlighted transaction row to open it.",
    ),
    E.Step(
        id="plans.assign",
        title="Give every dollar a job",
        body="Assign $50 to Dining. The left-to-assign figure and the "
             "envelope bar both move.",
        screen="Plans",
        target=lambda app: _plans(app).action_buttons["Assign money"],
        signal=(lambda app: _plans(app), "data_modified"),
        check=_assign_ok,
        warning=_assign_warning,
        hint="Press Assign money, choose Dining, enter 50.",
    ),
    E.Step(
        id="plans.cover",
        title="When an envelope runs out",
        body="Groceries is overspent. Press Cover it and move money into it \u2014 "
             "the card turns from red back to normal.",
        screen="Plans",
        target=_cover_button,
        signal=(lambda app: _plans(app), "data_modified"),
        hint="Find the red Groceries envelope and press Cover it.",
    ),
    E.Step(
        id="reports.statement",
        title="The formal statements",
        body="Switch the statement to Balance Sheet. It is drawn from the same "
             "transactions, read-only.",
        screen="Simple Reports",
        target=lambda app: _reports(app).report_type_combo,
        signal=(lambda app: _reports(app).report_type_combo, "currentIndexChanged"),
        check=_check_reports_balance_sheet,
        hint="The Type list is the first control on the Reports screen.",
    ),
    E.Step(
        id="reports.chart",
        title="One picture of the month",
        body="Change the chart to Expense Breakdown.",
        screen="Simple Reports",
        target=lambda app: _reports(app).chart_type_combo,
        signal=(lambda app: _reports(app).chart_type_combo, "currentIndexChanged"),
        check=_check_reports_pie,
        hint="The Chart card holds the chart type list.",
    ),
    E.Step(
        id="investments.crypto",
        title="What you own",
        body="Switch to Crypto. Holdings, cost and unrealized gain all come "
             "from the same engine as the full view.",
        screen="Simple Investments",
        target=lambda app: _investments(app).btn_crypto,
        signal=(lambda app: _investments(app).btn_crypto, "clicked"),
        check=_check_crypto,
        hint="Press the Crypto button above the holdings.",
    ),
    E.Step(
        id="taxes.details",
        title="The year in one place",
        body="Show the details. Exporting and saving carry-forwards are the "
             "two buttons underneath.",
        screen="Simple Taxes",
        target=lambda app: _taxes(app).details_button,
        signal=(lambda app: _taxes(app).details_button, "clicked"),
        check=_check_tax_details,
        hint="Press Show details on the tax card.",
    ),
    E.Step(
        id="sync.log",
        title="Your phone",
        body="Press Start when you are ready to pair; it shows a code and a QR. "
             "The log below records every sync.",
        screen="Simple Sync",
        target=_sync_log,
        poll=_check_sync_log,
        hint="Click the Sync Log card to open it.",
    ),
    E.Step(
        id="done",
        title="That's the tour",
        body="You have seen the whole simple view. The full tour goes deeper "
             "into each screen \u2014 about five more minutes.",
        next_label="Done",
        is_finale=True,
    ),
)


# ------------------------------------------------------------------- full
FULL_STEPS = (
    E.Step(
        id="home.accounts",
        title="Your accounts",
        body="Balances come from the ledger, not from the screen. Money you owe "
             "is shown in red.",
        screen="Simple Home",
        target=lambda app: _home(app).accounts_card,
    ),
    E.Step(
        id="home.budget",
        title="The budget at a glance",
        body="Envelopes are shown overspent first. Plans has the full month.",
        screen="Simple Home",
        target=lambda app: _home(app).budget_card,
    ),
    E.Step(
        id="money.period",
        title="Any period",
        body="Switch to Last month. Search and the account filter combine with it.",
        screen="Simple Money",
        target=lambda app: _money(app).period_combo,
        signal=(lambda app: _money(app).period_combo, "currentIndexChanged"),
        check=_check_last_month,
    ),
    E.Step(
        id="money.account",
        title="One account at a time",
        body="Filter the list to a single account.",
        screen="Simple Money",
        target=lambda app: _money(app).account_combo,
        signal=(lambda app: _money(app).account_combo, "currentIndexChanged"),
        check=_check_one_account,
    ),
    E.Step(
        id="money.more",
        title="There is always more",
        body="The list loads a page at a time. Voided and reversing entries are "
             "hidden here and shown on the full Transactions screen.",
        screen="Simple Money",
        target=lambda app: _money(app).rows_host,
    ),
    E.Step(
        id="money.import",
        title="Bring in a statement",
        body="Bank files are checked and previewed before anything is posted. "
             "OFX and QFX are the statement downloads most banks offer \u2014 "
             "QFX is Quicken's version of the open OFX format \u2014 and PDF "
             "and CSV work here too. Choose a file when you have one; nothing "
             "is added yet.",
        screen="Simple Money",
        target=lambda app: _money(app).import_card,
    ),
    E.Step(
        id="plans.month",
        title="Any month",
        body="Step back a month. Assignments are kept per month, so nothing "
             "is lost when you move between them.",
        screen="Plans",
        target=lambda app: _plans(app).prev_button,
        signal=(lambda app: _plans(app).prev_button, "clicked"),
    ),
    E.Step(
        id="plans.move",
        title="Move money between envelopes",
        body="Move money from one envelope to another without changing your income.",
        screen="Plans",
        target=lambda app: _plans(app).action_buttons["Move money"],
        signal=(lambda app: _plans(app), "data_modified"),
    ),
    E.Step(
        id="plans.add",
        title="A new envelope",
        body="Add an envelope and link it to a spending account so it tracks real "
             "spending.",
        screen="Plans",
        target=lambda app: _plans(app).action_buttons["Add envelope"],
        signal=(lambda app: _plans(app), "data_modified"),
    ),
    E.Step(
        id="reports.compare",
        title="Compare periods",
        body="Turn Compare on to see this period next to another one.",
        screen="Simple Reports",
        target=lambda app: _reports(app).report_compare_checkbox,
        signal=(lambda app: _reports(app).report_compare_checkbox, "toggled"),
        check=_check_compare,
    ),
    E.Step(
        id="reports.export",
        title="Take it with you",
        body="Export statement writes the current report to an XLSX file. It only "
             "reads; nothing is changed.",
        screen="Simple Reports",
        target=lambda app: _reports(app).export_button,
    ),
    E.Step(
        id="investments.holdings",
        title="Holdings and gains",
        body="The table is per position and per account; the lots page under it "
             "shows what each sale was matched against.",
        screen="Simple Investments",
        target=lambda app: _investments(app).btn_investments,
        signal=(lambda app: _investments(app).btn_investments, "clicked"),
    ),
    E.Step(
        id="sync.start",
        title="Pairing is the only network step",
        body="Start opens a local server on your network and shows the pairing "
             "code. Stop closes it. Nothing leaves this machine.",
        screen="Simple Sync",
        target=lambda app: _sync(app).sync_start_button,
    ),
    E.Step(
        id="taxes.export",
        title="The tax pack",
        body="Edit profile fills the year's figures; Export XLSX writes the pack "
             "for your preparer.",
        screen="Simple Taxes",
        target=lambda app: _taxes(app).btn_export,
    ),
    E.Step(
        id="full.done",
        title="That's everything",
        body="Both tours are always available in Settings. Your practice data is "
             "gone; your real books were never touched.",
        next_label="Done",
        is_finale=True,
    ),
)


TOURS = {
    E.TOUR_CORE: E.Tour(id=E.TOUR_CORE, label="2-minute tour", steps=CORE_STEPS),
    E.TOUR_FULL: E.Tour(id=E.TOUR_FULL, label="full tour", steps=FULL_STEPS),
}
