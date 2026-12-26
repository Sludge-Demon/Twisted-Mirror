from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_active_recursive_pending_folder_picker_and_drop(tmp_path):
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.pop("QT_QUICK_CONTROLS_STYLE", None)
    environment.update({
        "QT_QPA_PLATFORM": "offscreen",
        "QT_QUICK_BACKEND": "software",
        "QT_MEDIA_BACKEND": "ffmpeg",
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "PYTHONPATH": os.pathsep.join([str(project_root / "src"), environment.get("PYTHONPATH", "")]),
    })
    completed = subprocess.run(
        [sys.executable, str(project_root / "tests/fixtures/gui_184_pending_folders.py"), str(tmp_path / "fixtures")],
        cwd=project_root, env=environment, capture_output=True, text=True, timeout=90,
    )
    diagnostics = completed.stdout + completed.stderr
    if "libEGL.so.1" in diagnostics:
        pytest.skip("Qt EGL not available")
    assert completed.returncode == 0, diagnostics
    assert "GUI 1.8.4 pending folders OK" in diagnostics
    assert "TypeError:" not in diagnostics and "ReferenceError:" not in diagnostics, diagnostics
    assert "Binding loop" not in diagnostics, diagnostics
