from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


@pytest.fixture(autouse=True)
def isolate_settings(tmp_path, monkeypatch):
    """Never read or write the user's actual settings, on Windows or Linux.

    GUI subprocesses inherit both locations. Each test gets a different
    directory so its preference edits cannot leak to the next test.
    """
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
