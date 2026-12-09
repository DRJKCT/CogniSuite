"""
tour_pro.py ver 0.1
For CogniFinance ver 0.9.73

The fourteen Pro tab tours and their order.

Each tour is three steps: what the screen is, the one thing to look at or try,
and a finale that returns to the checklist. The screen name is the stack name in
BudgetApp, so the runner navigates with the same call the Simple tours use. A
step's target is a function of the running app; the finale targets the tab
itself so no step is ever left without a cutout.
"""
from typing import Dict, List, Tuple

import tour_engine as E

#: slug -> the BudgetApp attribute holding that screen.
TAB_ATTRS = {
    "overview": "tab_overview",
    "reconciliation": "tab_reconcile",
    "transactions": "tab_transactions",
    "add_edit": "tab_transactions2",
    "budgets": "tab_budgets",
    "recurring": "tab_recurring",
    "investments": "tab_investments",
    "charts": "tab_charts",
    "reports": "tab_reports",
    "accounts": "tab_accounts",
    "balance_sheet": "tab_balance",
    "category_rules": "tab_rules",
    "taxes": "tab_taxes",
    "mobile_sync": "tab_sync",
}

#: slug -> the screen name in the sidebar and the stacked widget.
SCREENS = {
    "overview": "Overview",
    "reconciliation": "Reconciliation",
    "transactions": "Transactions",
    "add_edit": "Add/Edit",
    "budgets": "Budgets",
    "recurring": "Recurring",
    "investments": "Investments",
    "charts": "Charts",
    "reports": "Reports",
    "accounts": "Accounts",
    "balance_sheet": "Balance Sheet",
    "category_rules": "Category Rules",
    "taxes": "Taxes",
    "mobile_sync": "Mobile Sync",
}

#: Sidebar order, the same order the checklist shows.
PRO_SLUGS: List[str] = [
    "overview", "reconciliation", "transactions", "add_edit", "budgets",
    "recurring", "investments", "charts", "reports", "accounts",
    "balance_sheet", "category_rules", "taxes", "mobile_sync",
]

INTRO: Dict[str, str] = {
    "overview": "Everything here is read from your books: this month's income "
                "and spending, your accounts, your envelopes and what came in "
                "most recently.",
    "reconciliation": "Reconciliation compares your books to a statement, one "
                      "account at a time. You pick the account, then tick the "
                      "entries that have cleared.",
    "transactions": "Every entry lives here, including the voided and reversing "
                    "ones the simple view hides. The filters narrow the list.",
    "add_edit": "This screen posts a transfer between two accounts and lists "
                "what came before it. It never touches a category.",
    "budgets": "Envelopes are funded out of income and spent down by category. "
               "The table is the month at a glance; assigning happens in the "
               "dialogs.",
    "recurring": "Recurring patterns are spotted in your history and confirmed "
                 "here. A confirmed pattern can be used when budgeting.",
    "investments": "This half holds your positions, their activity, the tax "
                   "lots behind each sale, and the setup for accounts.",
    "charts": "Charts draw from the same transactions as the reports. Nothing "
              "is recalculated for the picture.",
    "reports": "The formal statements: income and expense, balance sheet, and "
               "the period comparison behind the Compare box.",
    "accounts": "Your chart of accounts. Balances come from the ledger, not "
                "from the screen, and money you owe is shown separately.",
    "balance_sheet": "The balance sheet is drawn from the same transactions, "
                     "read-only. Foreign accounts get their own section below.",
    "category_rules": "Rules map imported descriptions to categories, so the "
                      "next import lands in the right envelope without editing "
                      "every row.",
    "taxes": "The tax tab assembles the year from your books and writes the "
             "pack for your preparer. Nothing is uploaded.",
    "mobile_sync": "Pairing is the only network step. Start opens a local "
                   "server on your network and shows a code; nothing leaves "
                   "this machine.",
}

FOCUS: Dict[str, Tuple[str, str]] = {
    "overview": (
        "Scroll this page",
        "The bell in the corner holds notifications. The buttons below it "
        "import statements \u2014 a PDF, a CSV, or an OFX/QFX bank feed "
        "downloaded from your bank \u2014 export the ledger and take a backup.",
    ),
    "reconciliation": (
        "Choose an account",
        "This list picks which account you are reconciling. Nothing is "
        "committed until you finish the reconciliation.",
    ),
    "transactions": (
        "Filter the list",
        "Type in the filter box; the table narrows as you type. The account "
        "list beside it does the same for one account.",
    ),
    "add_edit": (
        "The posting fields",
        "Description, the two accounts and the amount are next. Nothing posts "
        "until you press the button, so typing here is safe.",
    ),
    "budgets": (
        "The envelope table",
        "Each row is one envelope with what it was given and what is left. "
        "Assigning and moving money are in the dialogs, not inline.",
    ),
    "recurring": (
        "Detected candidates",
        "The candidates table holds what the app has spotted in your history. "
        "Confirm one when you recognise it; it is not applied automatically.",
    ),
    "investments": (
        "The four views",
        "Holdings, Activity, Tax and Setup switch the half without leaving the "
        "screen. The toolbar above them starts each action.",
    ),
    "charts": (
        "Change the chart",
        "The type list redraws the chart from the same data. Nothing is saved "
        "by looking.",
    ),
    "reports": (
        "Choose a statement",
        "The type list switches between the statements. Export writes the "
        "current one to a spreadsheet.",
    ),
    "accounts": (
        "The account table",
        "Every account is listed with its type. Adding, editing and deleting "
        "live in the buttons beneath the table.",
    ),
    "balance_sheet": (
        "Read the sheet",
        "Assets, liabilities and equity, with the foreign-currency accounts in "
        "their own table at the end.",
    ),
    "category_rules": (
        "The rules table",
        "The table lists what is already mapped. Adding a rule from here "
        "changes how future imports are filed.",
    ),
    "taxes": (
        "The summary",
        "The summary follows the template you pick. The buttons below export "
        "the pack or edit the profile behind it.",
    ),
    "mobile_sync": (
        "Status and log",
        "The status line and the log show what the server is doing. Do not "
        "press Start during the tour; pairing is a real network step.",
    ),
}

#: slug -> the control every step points at. It is always a read-only control;
#: the whole tab is never a cutout, because that would make its write buttons
#: clickable while the tour is live.
FOCUS_TARGETS = {
    "overview": lambda app: app.overview_text,
    "reconciliation": lambda app: app.tab_reconcile.account_combo,
    "transactions": lambda app: app.tab_transactions.filter_search,
    "add_edit": lambda app: app.tab_transactions2.tx_desc,
    "budgets": lambda app: app.tab_budgets.envelope_table,
    "recurring": lambda app: app.tab_recurring.candidate_table,
    "investments": lambda app: app.tab_investments.investments_subtab.tabs,
    "charts": lambda app: app.tab_charts.chart_type_combo,
    "reports": lambda app: app.tab_reports.report_type_combo,
    "accounts": lambda app: app.accounts_table,
    "balance_sheet": lambda app: app.balance_text,
    "category_rules": lambda app: app.tab_rules.rules_table,
    "taxes": lambda app: app.tab_taxes.status_label,
    "mobile_sync": lambda app: app.tab_sync.sync_state_label,
}


def _steps(slug: str) -> Tuple[E.Step, ...]:
    screen = SCREENS[slug]
    target = FOCUS_TARGETS[slug]
    focus_title, focus_body = FOCUS[slug]
    return (
        E.Step(
            id=f"pro_{slug}_intro",
            title=screen,
            body=INTRO[slug],
            screen=screen,
            target=target,
        ),
        E.Step(
            id=f"pro_{slug}_focus",
            title=focus_title,
            body=focus_body,
            screen=screen,
            target=target,
            hint="Look at the highlighted control, then press Next.",
        ),
        E.Step(
            id=f"pro_{slug}_done",
            title=f"That's {screen}",
            body="Back to the tutorial list when you are ready; the others are "
                 "there whenever you want them.",
            screen=screen,
            target=target,
            next_label="Back to tutorials",
            is_finale=True,
        ),
    )


PRO_TOURS: Dict[str, E.Tour] = {
    f"pro_{slug}": E.Tour(id=f"pro_{slug}", label=SCREENS[slug], steps=_steps(slug))
    for slug in PRO_SLUGS
}

#: (slug, label, tour id) in sidebar order, for the checklist.
PRO_ORDER: List[Tuple[str, str, str]] = [
    (slug, SCREENS[slug], f"pro_{slug}") for slug in PRO_SLUGS
]
