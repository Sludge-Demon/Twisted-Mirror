"""Focused Reveal tooltip and layout-autosave default regressions."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from twisted_mirror.settings import AppSettings, SettingsStore


def test_layout_autosave_delay_default_preserves_saved_preferences(tmp_path):
    store = SettingsStore(base_dir=tmp_path)
    assert AppSettings().layout_autosave_delay_ms == 10_000
    assert store.load().layout_autosave_delay_ms == 10_000

    # An older file without the preference gets the new default, without
    # changing any other setting. An existing explicit value keeps its meaning.
    store.path.write_text(json.dumps({"layout_save_mode": "auto"}), encoding="utf-8")
    assert store.load().layout_autosave_delay_ms == 10_000
    assert store.load().layout_save_mode == "auto"
    for delay in (2_000, 13_000):
        settings = store.load()
        settings.layout_autosave_delay_ms = delay
        store.save(settings)
        assert store.load().layout_autosave_delay_ms == delay
        assert store.load().layout_save_mode == "auto"


def test_qml_focused_reveal_tooltip_and_autosave_default(tmp_path):
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.pop("QT_QUICK_CONTROLS_STYLE", None)
    environment.update({
        "QT_QPA_PLATFORM": "offscreen",
        "QT_QUICK_BACKEND": "software",
        "QT_MEDIA_BACKEND": "ffmpeg",
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "PYTHONPATH": os.pathsep.join([str(project_root / "src"), environment.get("PYTHONPATH", "")]),
    })
    completed = subprocess.run(
        [sys.executable, str(project_root / "tests/fixtures/gui_184_reveal_tooltip.py"), str(tmp_path / "fixtures")],
        cwd=project_root, env=environment, capture_output=True, text=True, timeout=40, check=False,
    )
    diagnostics = completed.stdout + completed.stderr
    if "libEGL.so.1" in diagnostics:
        pytest.skip("Qt EGL not available")
    assert completed.returncode == 0, diagnostics
    assert "GUI focused Reveal tooltip OK" in diagnostics
    assert "TypeError:" not in diagnostics and "ReferenceError:" not in diagnostics and "Binding loop" not in diagnostics, diagnostics
