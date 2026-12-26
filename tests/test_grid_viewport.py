"""Actual QML viewport identity and scroll position regression."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize("scale", ["1", "2"])
def test_smart_grid_viewport_tracking(tmp_path, scale):
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.pop("QT_QUICK_CONTROLS_STYLE", None)
    environment.update({
        "QT_QPA_PLATFORM": "offscreen",
        "QT_QUICK_BACKEND": "software",
        "QT_MEDIA_BACKEND": "ffmpeg",
        "QT_SCALE_FACTOR": scale,
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "PYTHONPATH": os.pathsep.join([str(project_root / "src"), environment.get("PYTHONPATH", "")]),
    })
    # Cold HOST loads, a verified save, a recursive folder import, and
    # decoding may each legitimately take considerably longer on Windows.
    # The fixture has individual 180s I/O bounds and 12s UI bounds.
    completed = subprocess.run(
        [sys.executable, str(project_root / "tests/fixtures/gui_186_grid_scroll.py"), str(tmp_path / "fixtures")],
        cwd=project_root, env=environment, capture_output=True, text=True, timeout=1800, check=False,
    )
    diagnostics = completed.stdout + completed.stderr
    if "libEGL.so.1" in diagnostics:
        pytest.skip("Qt EGL not available")
    assert completed.returncode == 0, diagnostics
    assert "GUI stable Grid viewport OK" in diagnostics
    assert "TypeError:" not in diagnostics and "ReferenceError:" not in diagnostics and "Binding loop" not in diagnostics, diagnostics
