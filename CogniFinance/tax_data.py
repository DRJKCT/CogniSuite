# tax_data.py
# For CogniFinance -- the shared tax calculation pipeline.
#
# The Pro Taxes tab (tax_tab.py) and the Simple Mode Taxes screen
# (simple_tax_tab.py) must produce identical numbers. This module holds the
# one copy of the pipeline that turns a loaded template set into a result, so
# the two screens cannot drift apart.
#
# Pure Python, no Qt. Everything it needs is passed in.

from typing import Dict, List, Tuple

from tax_calculator import TaxCalculator

try:
    # Optional: keeps sheltered-account (TFSA/RRSP-style) investment activity
    # out of the buckets. A build without the investment module simply omits
    # the file, and this becomes a pass-through.
    import investment_tax_feed
except ImportError:                                   # pragma: no cover
    investment_tax_feed = None


def exclude_sheltered(gl, aggregates: Dict[str, object], category_map: Dict,
                      start_date: str, end_date: str) -> Tuple[Dict[str, object], List[str]]:
    """Take sheltered-account investment activity out of the bucket totals.

    Returns (aggregates, notes). Sheltered and taxable positions post to the
    same ledger accounts, so a category map that includes those accounts would
    otherwise count a TFSA's gains as taxable. A no-op when the feed isn't
    installed or the map is empty; `notes` says what was left out, or that it
    could not be checked.
    """
    if investment_tax_feed is None or not category_map:
        return aggregates, []
    return investment_tax_feed.exclude_sheltered(
        gl, aggregates, category_map, start_date, end_date)


def prepare_estimate(gl, profile_manager, template_set,
                     section_name: str) -> Tuple[dict, List[str]]:
    """Run the whole calculation for a loaded template set.

    Steps, in order:
      1. Load the profile section for `section_name` (category map + inputs).
      2. Merge last year's carry-forwards *under* the user's own inputs, so an
         explicitly entered value always wins.
      3. Aggregate each declared bucket over the template's own tax period.
      4. Remove sheltered-account activity from those totals.
      5. Run TaxCalculator.compute().

    Returns (result, sheltered_notes). `result` is the calculator's dict.
    Raises tax_calculator.ComputationBlockedError when a required user input is
    blank, and any other calculator error unchanged -- both callers handle
    those themselves.
    """
    section_data = profile_manager.load_section(section_name) or {
        "category_map": {},
        "user_inputs": {},
        "skipped_inputs": [],
    }
    category_map = section_data.get("category_map", {})

    carried = profile_manager.carryforward_inputs_for(section_name, template_set.tax_year)
    if carried:
        section_data = dict(section_data)
        section_data["user_inputs"] = {**carried, **section_data.get("user_inputs", {})}

    start_date, end_date = template_set.tax_period.start, template_set.tax_period.end
    aggregates = gl.aggregate_by_category(start_date, end_date, category_map)
    aggregates, sheltered_notes = exclude_sheltered(
        gl, aggregates, category_map, start_date, end_date)

    result = TaxCalculator(template_set, section_data, aggregates).compute()
    return result, sheltered_notes
