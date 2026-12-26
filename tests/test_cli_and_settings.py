from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image

from twisted_mirror.cli import main
from twisted_mirror.settings import AppSettings, SettingsStore


def test_cli_round_trip(tmp_path: Path, capsys) -> None:
    host = tmp_path / "host.png"
    target = tmp_path / "target.png"
    embedded = tmp_path / "embedded.png"
    restored = tmp_path / "restored.png"
    Image.new("RGB", (20, 20), "navy").save(host)
    Image.new("RGBA", (13, 17), (90, 180, 220, 120)).save(target)

    assert main([
        "embed",
        str(host),
        str(target),
        "-o",
        str(embedded),
        "--profile",
        "standard_text",
        "--chunk-kib",
        "64",
    ]) == 0
    assert main(["inspect", str(embedded), "--json"]) == 0
    assert main(["verify", str(embedded)]) == 0
    assert main(["extract", str(embedded), "-o", str(restored)]) == 0
    assert restored.read_bytes() == target.read_bytes()
    assert "Verified" in capsys.readouterr().out


def test_settings_round_trip(tmp_path: Path) -> None:
    store = SettingsStore(base_dir=tmp_path)
    settings = AppSettings(
        profile="private_text",
        animation_style="fade",
        animation_duration_ms=900,
        crack_sound_enabled=False,
        crack_volume=22,
        whoosh_volume=44,
        audio_volume=63,
        audio_muted=True,
        target_button_style="text",
        gradual_reveal=False,
        grid_reveal_interval_ms=1800,
        follow_reveal_folders=True,
        focused_revealing=True,
        focused_reveal_interval_ms=4200,
        random_animation=False,
        auto_reveal_unencrypted=True,
        shortcut_bindings={"reveal_hide": "Alt+R"},
        embedded_output_folder=str(tmp_path),
        extracted_output_folder=str(tmp_path / "extract"),
        rewrite_original_on_removal=True,
        window_width=1440,
        split_ratio=0.42,
    )
    store.save(settings)
    restored = store.load()
    assert restored.profile == "private_text"
    assert restored.animation_style == "fade"
    assert restored.crack_sound_enabled is False
    assert restored.crack_volume == 22
    assert restored.whoosh_volume == 44
    assert restored.audio_volume == 63
    assert restored.audio_muted is True
    assert restored.target_button_style == "text"
    assert restored.gradual_reveal is False
    assert restored.grid_reveal_interval_ms == 1800
    assert restored.follow_reveal_folders is True
    assert restored.focused_reveal_interval_ms == 4200
    assert restored.random_animation is False
    assert restored.auto_reveal_unencrypted is True
    assert restored.shortcut_bindings["reveal_hide"] == "Alt+R"
    assert restored.shortcut_bindings["select_all"] == "Ctrl+A"
    assert restored.embedded_output_folder == str(tmp_path)
    assert restored.extracted_output_folder == str(tmp_path / "extract")
    assert restored.rewrite_original_on_removal is True
    assert restored.window_width == 1440
    assert restored.split_ratio == 0.42


def test_fresh_15_defaults() -> None:
    settings = AppSettings()
    assert settings.profile == "standard_text"
    assert settings.chunk_text_bytes == 512 * 1024
    assert settings.compression == "auto"
    assert settings.verify_after_write is False
    assert settings.target_button_style == "icons"
    assert settings.gradual_reveal is True
    assert settings.grid_reveal_interval_ms == 500
    assert settings.follow_reveal_folders is True
    assert AppSettings.from_mapping({"gradual_reveal": True}).follow_reveal_folders is True
    assert settings.focused_revealing is True
    assert settings.focused_reveal_interval_ms == 5000
    assert settings.rewrite_original_on_removal is True
    assert settings.encryption_enabled is True
    assert settings.hide_encrypted_details is True
    assert settings.random_animation is True
    assert settings.animation_style == "fade"
    assert settings.animation_duration_ms == 1000
    assert settings.crack_volume == 75
    assert settings.whoosh_volume == 50



def test_grid_reveal_defaults_migration_and_precision(tmp_path: Path) -> None:
    store = SettingsStore(base_dir=tmp_path)
    assert store.load().grid_reveal_interval_ms == 500
    assert store.load().follow_reveal_folders is True

    # An older file without these fields inherits the new defaults.
    store.path.write_text(json.dumps({"gradual_reveal": False}), encoding="utf-8")
    restored = store.load()
    assert restored.gradual_reveal is False
    assert restored.grid_reveal_interval_ms == 500
    assert restored.follow_reveal_folders is True

    # Existing explicit choices are not migrated to the new defaults, and
    # sub-tenth-second preferences are still supported by the scheduler.
    store.path.write_text(json.dumps({
        "gradual_reveal": True,
        "grid_reveal_interval_ms": 3000,
        "follow_reveal_folders": False,
    }), encoding="utf-8")
    restored = store.load()
    assert restored.grid_reveal_interval_ms == 3000
    assert restored.follow_reveal_folders is False
    for interval, expected in ((0, 0), (30, 30), (1234, 1234), (60000, 60000),
                               (-1, 0), (60001, 60000)):
        restored.grid_reveal_interval_ms = interval
        store.save(restored)
        reloaded = store.load()
        assert reloaded.grid_reveal_interval_ms == expected
        assert reloaded.follow_reveal_folders is False


def test_legacy_output_folder_migrates_to_both_destinations(tmp_path: Path) -> None:
    store = SettingsStore(base_dir=tmp_path)
    store.path.write_text(
        json.dumps({"default_output_folder": str(tmp_path)}), encoding="utf-8"
    )
    restored = store.load()
    assert restored.embedded_output_folder == str(tmp_path)
    assert restored.extracted_output_folder == str(tmp_path)


def test_audio_assets_are_packaged() -> None:
    assets = Path(__file__).resolve().parents[1] / "src" / "twisted_mirror" / "assets"
    assert (assets / "glass-crack.mp3").stat().st_size > 10_000
    assert (assets / "whoosh.mp3").stat().st_size > 10_000


def test_combined_launcher_exposes_cli() -> None:
    project_root = Path(__file__).resolve().parents[1]
    completed = subprocess.run(
        [
            sys.executable,
            str(project_root / "run_twisted_mirror.py"),
            "--cli",
            "--version",
        ],
        cwd=project_root,
        text=True,
        capture_output=True,
        timeout=8,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "1.0.0"


def test_documentation_describes_mixed_media_release() -> None:
    project_root = Path(__file__).resolve().parents[1]
    readme = (project_root / "README.md").read_text(encoding="utf-8")
    format_spec = (project_root / "FORMAT.md").read_text(encoding="utf-8")
    assert "# Twisted Mirror 1.0.0" in readme
    for screenshot in ("mixed-media-grid-1.0.0.png", "document-viewer-1.0.0.png",
                       "toolbar-order-1.0.0.png", "settings-privacy-1.0.0.png",
                       "settings-interface-1.0.0.png", "pending-folder-import-1.0.0.png"):
        # Reference images belong in the repository; the public README may
        # display only a subset without making the application unbuildable.
        assert (project_root / "docs" / screenshot).is_file()
    import re

    for reference in re.findall(r"\bdocs/[A-Za-z0-9._/-]+\.png\b", readme):
        assert (project_root / reference).is_file(), f"Missing README image: {reference}"
    from twisted_mirror.help_text import REFERENCE_GUIDE
    assert "TWISTED MIRROR 1.0.0" in REFERENCE_GUIDE
    assert "Reveal with unlocks" in REFERENCE_GUIDE and "Toolbar order" in REFERENCE_GUIDE
    assert "Twisted Mirror Capsule Format v1–v3" in format_spec


def test_17_color_scheme_validates_and_persists(tmp_path):
    import pytest
    from twisted_mirror.settings import AppSettings, SettingsStore
    store=SettingsStore(base_dir=tmp_path)
    settings=AppSettings.from_mapping({"appearance_colors":{"selection":"#FF3344","check":"#112233"}})
    store.save(settings)
    assert store.load().appearance_colors["selection"]=="#ff3344"
    assert store.load().appearance_colors["check"]=="#112233"
    assert store.load().appearance_colors["accent"]=="#8da7ff"
    with pytest.raises(ValueError):AppSettings.from_mapping({"appearance_colors":{"text":"#bad"}})


def test_settings_are_isolated_on_both_platforms(tmp_path,monkeypatch):
    # The autouse fixture isolates settings even when APPDATA rather than
    # XDG_CONFIG_HOME is the platform-specific SettingsStore root.
    with monkeypatch.context() as m:
        m.setattr(sys,"platform","win32")
        store=SettingsStore()
        assert store.path==tmp_path/"appdata"/"TwistedMirror"/"settings.json"
        assert not store.path.exists()
        store.save(AppSettings(follow_reveal_folders=False))
        assert not store.load().follow_reveal_folders
    with monkeypatch.context() as m:
        m.setattr(sys,"platform","linux")
        store=SettingsStore()
        assert store.path==tmp_path/"config"/"TwistedMirror"/"settings.json"
        assert not store.path.exists()
        assert store.load().follow_reveal_folders


def test_toolbar_order_migration_and_roundtrip(tmp_path):
    from twisted_mirror.settings import DEFAULT_TOOLBAR_ORDER
    default = list(DEFAULT_TOOLBAR_ORDER)
    assert AppSettings().toolbar_order == default
    store = SettingsStore(base_dir=tmp_path)
    for malformed in (None, {}, "open_host", 12):
        store.path.write_text(json.dumps({"toolbar_order": malformed, "audio_volume": 17}))
        current = store.load()
        assert current.toolbar_order == default
        assert current.audio_volume == 17
    store.path.write_text(json.dumps({"toolbar_order": ["settings", None, "settings", "retired", {}, "add_files"], "audio_volume": 17}))
    current = store.load()
    expected = ["settings", "add_files"] + [command for command in default if command not in ("settings", "add_files")]
    assert current.toolbar_order == expected
    assert current.audio_volume == 17
    store.save(current)
    assert store.load().toolbar_order == expected
    current.toolbar_order.reverse()
    assert AppSettings().toolbar_order == default
