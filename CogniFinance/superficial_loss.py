# superficial_loss.py
# For CogniFinance -- the arithmetic of Canada's superficial loss rule.
#
# Pure functions only: no database, no ledger, no Qt. The investment engine
# gathers the facts (what was sold, what was acquired, what is held) and
# this module turns them into numbers, so the rule can be tested on its own
# against published worked examples.
#
# The rule, in the form this module implements it (CRA's administrative
# formula): a capital loss on selling identical property is a SUPERFICIAL
# loss, and is denied, to the extent that the same or identical property was
# acquired by you or an affiliated person in the 61-day period running from
# 30 days before to 30 days after the sale AND is still owned at the end of
# that period:
#
#       denied = loss x least(S, P, B) / S
#
#       S = units sold,
#       P = units acquired in the 61-day period,
#       B = units owned at the end of the period (30 days after the sale).
#
# Where the denied amount goes is not decided here (the engine does that):
# normally it is added to the cost base of the replacement ("substituted")
# units, but it is lost for good when they sit in a registered account or
# belong to an affiliated person whose cost base this app doesn't track.
#
# Dates should be SETTLEMENT dates, which is what the rule counts; this
# module only does arithmetic on whatever dates it is given.

from datetime import date as _date, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Hashable, List, Tuple

ZERO = Decimal("0")
CENT = Decimal("0.01")
WINDOW_DAYS = 30


def window(sale_date: str) -> Tuple[str, str]:
    """(first day, last day) of the 61-day period around a sale, inclusive:
    30 days before through 30 days after (leap days and month ends handled
    by real calendar arithmetic)."""
    d = _date.fromisoformat(sale_date)
    return ((d - timedelta(days=WINDOW_DAYS)).isoformat(), (d + timedelta(days=WINDOW_DAYS)).isoformat())


def in_window(day: str, sale_date: str) -> bool:
    start, end = window(sale_date)
    return start <= day <= end


def denied_amount(loss: Decimal, sold: Decimal, acquired: Decimal, held_at_end: Decimal) -> Decimal:
    """The superficial part of `loss` (a positive amount), to the cent.

    `sold`, `acquired` and `held_at_end` must be in the same units (see
    split_factor). Zero when there is nothing sold, no loss, or nothing
    acquired or still held; never more than the loss itself."""
    if loss <= ZERO or sold <= ZERO:
        return ZERO
    least = min(sold, max(acquired, ZERO), max(held_at_end, ZERO))
    if least <= ZERO:
        return ZERO
    return min((loss * least / sold).quantize(CENT, rounding=ROUND_HALF_UP), loss)


def allocate(amount: Decimal, weights: Dict[Hashable, Decimal]) -> Dict[Hashable, Decimal]:
    """Split `amount` across keys in proportion to `weights`, in whole cents
    that add up EXACTLY to `amount` (cumulative rounding: no key is more than
    a cent from its true share). Keys with a zero or negative weight get
    nothing; with no positive weight at all the result is empty. Order is
    deterministic (by key) so repeated runs give identical answers."""
    positive = {k: w for k, w in weights.items() if w > ZERO}
    total = sum(positive.values(), ZERO)
    if amount <= ZERO or total <= ZERO:
        return {}
    shares: Dict[Hashable, Decimal] = {}
    running = ZERO
    handed_out = ZERO
    keys = sorted(positive, key=lambda k: (str(type(k)), str(k)))
    for i, key in enumerate(keys):
        running += positive[key]
        cumulative = amount if i == len(keys) - 1 else (amount * running / total).quantize(CENT, rounding=ROUND_HALF_UP)
        shares[key] = cumulative - handed_out
        handed_out = cumulative
    return {k: v for k, v in shares.items() if v != ZERO}


def split_factor(splits: List[Tuple[str, Decimal]], from_date: str, to_date: str) -> Decimal:
    """What one unit held on `from_date` has become by `to_date` after the
    splits in `splits` ([(date, new/old ratio), ...]). A split counts when
    it happens strictly after `from_date` and on or before `to_date` --
    units bought on a split's own date are already post-split, matching how
    the engine applies a split."""
    factor = Decimal(1)
    for split_date, ratio in splits:
        if from_date < split_date <= to_date:
            factor *= ratio
    return factor
