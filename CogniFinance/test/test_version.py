"""
test_version.py -- one version, everywhere.

The sidebar footer and every module header must name the release the newest
Changelog entry describes. config.APP_VERSION is the single source the UI
reads, so a release that forgets to bump it fails here instead of shipping a
stale label.
"""
import os
import re
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt6")

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config


@pytest.fixture(scope="module")
def app():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def test_the_version_matches_the_newest_changelog_entry():
    text = (ROOT / "Changelog.md").read_text(encoding="utf-8")
    match = re.search(r"^\[(\d+\.\d+\.\d+)\]", text, re.M)
    assert match, "Changelog.md has no [x.y.z] entry"
    assert config.APP_VERSION == match.group(1), \
        f"APP_VERSION is {config.APP_VERSION}, changelog head is {match.group(1)}"


def test_the_sidebar_footer_shows_the_version(app):
    import ui_main

    sidebar = ui_main.CollapsibleSidebar(["Overview"])
    assert sidebar.footer_label.text() == f"v{config.APP_VERSION}"


def test_every_module_header_names_the_release():
    pattern = re.compile(r"CogniFinance ver (\d+\.\d+\.\d+)")
    skip = {".git", "__pycache__", "target", ".venv", "node_modules"}
    wrong = []

    for path in sorted(ROOT.rglob("*.py")):
        if any(part in skip for part in path.parts):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in pattern.finditer(text):
            if match.group(1) != config.APP_VERSION:
                wrong.append(f"{path.relative_to(ROOT).as_posix()}: {match.group(0)}")

    assert not wrong, "stale version headers:\n" + "\n".join(wrong)
