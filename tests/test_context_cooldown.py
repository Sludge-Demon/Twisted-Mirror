"""Configurable Focus → Grid delay, persistence, and native/QML gesture ownership."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from twisted_mirror import context_guard
from twisted_mirror.context_guard import ContextGuard
from twisted_mirror.settings import AppSettings, SettingsStore


def test_cooldown_defaults_and_settings_roundtrip(tmp_path):
    store = SettingsStore(base_dir=tmp_path)
    assert AppSettings().right_click_cooldown_ms == 500
    # A preference file from 1.8.2 has no cooldown key. Keep all other values.
    store.path.write_text(json.dumps({"target_button_style": "text", "audio_volume": 27}))
    legacy = store.load()
    assert legacy.right_click_cooldown_ms == 500
    assert legacy.target_button_style == "text" and legacy.audio_volume == 27
    for value in (0, 100, 1700, 10_000):
        legacy.right_click_cooldown_ms = value
        store.save(legacy)
        restored = store.load()
        assert restored.right_click_cooldown_ms == value
        assert restored.target_button_style == "text" and restored.audio_volume == 27


@pytest.mark.parametrize(("value", "normalized"), [
    (-100, 0), (12_000, 10_000), (1279, 1300), (1250, 1300),
    (0, 0), (100, 100), (500, 500), ("1700", 1700),
    (None, 500), (True, 500), ("bad", 500), ("NaN", 500), (float("inf"), 500),
])
def test_cooldown_normalization_preserves_other_settings(value, normalized):
    settings = AppSettings.from_mapping({
        "right_click_cooldown_ms": value, "target_button_style": "text", "audio_volume": 31,
    })
    assert settings.right_click_cooldown_ms == normalized
    assert settings.target_button_style == "text" and settings.audio_volume == 31


def test_context_guard_pending_commit_and_setting_snapshots(monkeypatch):
    # Replace the module's time reference, not the global time.monotonic that
    # event loops and pytest itself depend upon.
    now = [100.0]
    monkeypatch.setattr(context_guard, "time", SimpleNamespace(monotonic=lambda: now[0]))
    guard = ContextGuard()
    assert not guard.isBlocked()
    guard.begin()
    now[0] += 20
    assert guard.isBlocked()  # A still-queued return never expires before commit.
    guard.commit()
    assert guard._deadline == 120.5
    now[0] = 120.49
    assert guard.isBlocked()
    # Settings changes never shorten or extend this already committed deadline.
    guard.set_cooldown_ms(1700)
    assert guard._deadline == 120.5
    now[0] = 120.5
    assert not guard.isBlocked()
    guard.begin()
    guard.commit()
    assert guard._deadline == 122.2
    now[0] = 122.19
    assert guard.isBlocked()
    guard.set_cooldown_ms(0)
    assert guard.isBlocked()
    now[0] = 122.2
    assert not guard.isBlocked()
    guard.begin()
    now[0] += 20
    assert guard.isBlocked()  # Zero disables only the post-commit timer.
    guard.commit()
    assert guard._deadline == now[0]
    assert not guard.isBlocked()
    guard.begin()
    guard.set_cooldown_ms(1000)
    assert guard.isBlocked()
    guard.commit()
    assert guard._deadline == now[0] + 1.0


def test_qml_cooldown_settings_and_actual_focus_return(tmp_path):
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
        [sys.executable, str(project_root / "tests/fixtures/gui_context_cooldown.py"), str(tmp_path / "fixtures")],
        cwd=project_root, env=environment, capture_output=True, text=True, timeout=40,
    )
    diagnostics = completed.stdout + completed.stderr
    if "libEGL.so.1" in diagnostics:
        pytest.skip("Qt EGL not available")
    assert completed.returncode == 0, diagnostics
    assert "GUI configurable context cooldown OK" in diagnostics
    assert "TypeError:" not in diagnostics and "ReferenceError:" not in diagnostics and "Binding loop" not in diagnostics, diagnostics
