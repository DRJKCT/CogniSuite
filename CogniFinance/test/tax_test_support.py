# tax_test_support.py
# Shared by the tax-related tests. Where the app is importable (your repo)
# this does nothing. Where it isn't (e.g. a sandbox without sqlcipher3), it
# stubs ONLY the leaf modules the real tax modules need at import time --
# never tax_parser / tax_calculator / tax_profile / tax_tab themselves, so
# tests always exercise the real ones.

import importlib
import sys
import types
from decimal import Decimal, ROUND_HALF_UP


def _round_to_increment(value, increment, mode):
    return (value / increment).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * increment


_LEAF_STUBS = {
    "ledger": {"GeneralLedger": object, "ZERO": Decimal("0")},
    "tax_format": {
        "ROUNDING_MODES": ("half_up", "half_even", "down", "up"),
        "currency_minor_units": lambda currency: 2,
        "round_to_increment": _round_to_increment,
        "format_money": lambda *args, **kwargs: "",
    },
    "shipped_manifest": {"SHIPPED_TEMPLATE_MANIFEST": {}},
}


def ensure_leaf_modules():
    for name, attrs in _LEAF_STUBS.items():
        try:
            importlib.import_module(name)
        except ImportError:
            module = sys.modules.get(name) or types.ModuleType(name)
            for key, value in attrs.items():
                module.__dict__.setdefault(key, value)
            sys.modules[name] = module
