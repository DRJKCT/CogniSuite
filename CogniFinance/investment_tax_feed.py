# investment_tax_feed.py
# For CogniFinance -- keeps investment activity that is NOT reportable out
# of the tax buckets the tax tab computes from the ledger. Two kinds:
#
#   * SHELTERED-account activity (TFSA, RRSP, IRA ... whatever the user
#     flagged 'sheltered'), and
#   * superficial losses: capital losses Canada denies because the same
#     property was bought back within 30 days (see superficial_loss.py).
#
# The problem it solves: the investment engine posts gains, losses,
# dividends, interest and withholding tax to shared ledger accounts no
# matter which brokerage account a position lives in (an account's tax
# status can change later, and it only ever affects reporting). The tax
# tab builds each bucket by summing ledger accounts through the user's
# category map, so without help it would tax a TFSA's gains and let a
# denied loss reduce them.
#
# This module asks the engine how much of each shared account's activity
# must be left out and subtracts exactly that from the buckets those
# accounts are mapped to -- using the SAME account -> bucket (and sign)
# rules as GeneralLedger.aggregate_by_category, so the subtraction always
# lands on the bucket that included the amount in the first place. (A
# superficial loss that has been added to a replacement's cost base is
# already reversed in the ledger itself, so it is no longer subtracted.)
#
# Deliberately a separate, optional file: the tax tab imports it inside a
# try/except, so an investment-free ("stripped privacy") build just omits
# it and the tax tab behaves as before. It never writes anything, and it
# never fails silently: if the engine can't be consulted, the caller gets
# a note saying sheltered activity may be included.
#
# Not here: carry-forward rules, inclusion rates and the like. Those are
# declared by tax templates and executed by tax_calculator.py.

import logging
from decimal import Decimal
from typing import Any, Dict, List, Tuple

logger = logging.getLogger(__name__)

ZERO = Decimal("0")
CENT = Decimal("0.01")


def _has_investment_tables(gl) -> bool:
    """True when this database has ever used brokerage accounts. Checked
    first so merely opening the tax tab never creates the investment
    module's tables or ledger accounts for someone who doesn't use it."""
    conn, cur = gl._connect()
    try:
        cur.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'sql_investment_accounts'")
        return cur.fetchone() is not None
    finally:
        conn.close()


def excluded_activity(gl, start_date: str, end_date: str) -> Dict[str, Decimal]:
    """{ledger account: amount to leave out} for the period -- sheltered
    activity plus denied superficial losses (empty if the investment module
    was never used). Raises if the engine can't be consulted --
    exclude_sheltered() turns that into a visible note."""
    if not _has_investment_tables(gl):
        return {}
    from investment_engine import InvestmentEngine   # imported late: the module is optional
    return InvestmentEngine(gl).get_tax_exclusions(start_date, end_date)


sheltered_activity = excluded_activity    # the original name, kept for existing callers


def _account_rules(category_map: Dict[str, Any]) -> Dict[str, Tuple[str, int]]:
    """account -> (bucket, sign), built the way aggregate_by_category builds
    it (an account named under two buckets belongs to the last one)."""
    rules: Dict[str, Tuple[str, int]] = {}
    for bucket, entries in (category_map or {}).items():
        if isinstance(entries, str):
            entries = [entries]
        for entry in entries:
            if isinstance(entry, str):
                rules[entry] = (bucket, 1)
            elif isinstance(entry, dict) and entry.get("account"):
                sign = entry.get("sign", 1)
                rules[entry["account"]] = (bucket, -1 if sign == -1 else 1)
    return rules


def exclude_sheltered(gl, aggregates: Dict[str, Decimal], category_map: Dict[str, Any],
                      start_date: str, end_date: str) -> Tuple[Dict[str, Decimal], List[str]]:
    """Return (aggregates with sheltered activity taken out, notes).

    `aggregates` is what aggregate_by_category returned for `category_map`.
    Each note says which bucket lost how much, or that sheltered activity
    could not be checked. The input dict is not modified."""
    adjusted = dict(aggregates)
    try:
        activity = excluded_activity(gl, start_date, end_date)
    except Exception as e:
        logger.warning(f"investment_tax_feed: could not check sheltered activity: {e}")
        return adjusted, [
            f"Couldn't check for sheltered-account (TFSA/RRSP-style) investment activity or superficial "
            f"losses ({e}); if you have any, they may be included in these figures."
        ]
    if not activity:
        return adjusted, []

    rules = _account_rules(category_map)
    deltas: Dict[str, Decimal] = {}
    for account, amount in activity.items():
        rule = rules.get(account)
        if rule is not None:
            bucket, sign = rule
            deltas[bucket] = deltas.get(bucket, ZERO) + sign * amount

    notes: List[str] = []
    for bucket, delta in sorted(deltas.items()):
        if delta == ZERO or bucket not in adjusted:
            continue
        adjusted[bucket] = (adjusted[bucket] - delta).quantize(CENT)
        notes.append(f"Left out investment activity that isn't reportable (sheltered accounts, "
                     f"superficial losses) from '{bucket}' (net {delta}).")
    return adjusted, notes


def sheltered_revenue(gl, start_date: str, end_date: str) -> Decimal:
    """The part of the ledger's total INCOME (Revenue accounts) that is
    sheltered-account activity, for reconciliation checks that compare
    ledger income with bucket-assigned income. 0 if there is none, or if
    it can't be determined (that check is informational)."""
    try:
        activity = excluded_activity(gl, start_date, end_date)
    except Exception as e:
        logger.warning(f"investment_tax_feed: could not check sheltered activity: {e}")
        return ZERO
    total = ZERO
    for account, amount in activity.items():
        acc = gl.accounts.get(account)
        if acc is not None and acc.account_type in ("Income", "Revenue"):
            total += amount
    return total
