"""Checks on the repository itself: it is public, so nothing personal may be committed."""

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Built from parts so that this file does not match its own pattern.
HOME_PATH = re.compile("/(?:" + "Users" + "|" + "home" + r")/[A-Za-z0-9._-]+/")


def _tracked_text_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, check=True, capture_output=True, text=True
    ).stdout
    return [ROOT / line for line in out.splitlines() if line]


def test_no_home_directory_paths_in_tracked_files() -> None:
    offenders: list[str] = []
    for path in _tracked_text_files():
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, FileNotFoundError):
            continue
        for number, line in enumerate(text.splitlines(), start=1):
            if HOME_PATH.search(line):
                offenders.append(f"{path.relative_to(ROOT)}:{number}")
    assert offenders == []
