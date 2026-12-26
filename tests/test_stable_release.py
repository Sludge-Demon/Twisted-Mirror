"""Public version reset must not change the development HOST/settings formats."""
from __future__ import annotations

import json
import re
from pathlib import Path

from PIL import Image

from twisted_mirror import capsule
from twisted_mirror.constants import APP_NAME, APP_VERSION, DEFAULT_MAX_TARGET_BYTES, SUPPORTED_FORMAT_VERSIONS
from twisted_mirror.help_text import REFERENCE_GUIDE
from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images, remove_capsules
from twisted_mirror.organization import Organization
from twisted_mirror.settings import SettingsStore


def test_stable_release_version_identity():
    root = Path(__file__).resolve().parents[1]
    project = (root / "pyproject.toml").read_text(encoding="utf-8")
    assert re.search(r'^version\s*=\s*"([^"]+)"', project, re.MULTILINE).group(1) == APP_VERSION == "1.0.0"
    assert APP_NAME == "Twisted Mirror"
    assert SUPPORTED_FORMAT_VERSIONS == {1, 2, 3}
    assert REFERENCE_GUIDE.startswith("TWISTED MIRROR 1.0.0 · REFERENCE")
    for builder in ("build_windows.ps1", "build_linux.sh"):
        text = (root / "scripts" / builder).read_text(encoding="utf-8")
        assert f"--product-version={APP_VERSION}" in text
        assert f"--file-version={APP_VERSION}" in text


def test_development_producer_compatibility_and_stable_producer(tmp_path, monkeypatch):
    host = tmp_path / "host.png"
    plain_image = tmp_path / "image.png"
    plain_text = tmp_path / "notes.txt"
    protected = tmp_path / "protected.txt"
    Image.new("RGB", (18, 19), "navy").save(host)
    Image.new("RGBA", (11, 12), (90, 180, 220, 120)).save(plain_image)
    plain_text.write_text("Synthetic format-v2 target.", encoding="utf-8")
    protected.write_text("Synthetic format-v3 target.", encoding="utf-8")
    targets = [plain_image, plain_text, protected]
    passwords = [None, None, "test-password"]
    options = BuildOptions("standard_text", 65536)
    old_bundle = tmp_path / "development.png"
    # The producer label is the sole version-dependent capsule field. Build
    # a real old-labelled, mixed v1-v3 collection and reopen it in 1.0.0.
    with monkeypatch.context() as old:
        old.setattr(capsule, "APP_VERSION", "1.8.6")
        embed_images(host, targets, old_bundle, options, target_passwords=passwords)
    inspections = capsule.inspect_capsules(old_bundle, max_payload_bytes=DEFAULT_MAX_TARGET_BYTES, verify_payload=False)
    assert [r.manifest["version"] for r in inspections] == [1, 2, 3]
    assert all(r.manifest["software"] == "Twisted Mirror 1.8.6" for r in inspections)
    ids = [r.capsule_id for r in inspections]
    layout = Organization(old_bundle, ids)
    folder = layout.create("Development collection")
    layout.move(ids[:2], folder)
    reopened = Organization(old_bundle, ids)
    assert reopened.folders[folder] == "Development collection"
    assert reopened.children[folder] == ids[:2]
    for i, record in enumerate(inspections):
        restored = tmp_path / f"restored-{targets[i].name}"
        capsule.decode_capsule_to_path(old_bundle, restored, password=passwords[i],
                                       capsule_id=record.capsule_id, max_target_bytes=DEFAULT_MAX_TARGET_BYTES)
        assert restored.read_bytes() == targets[i].read_bytes()
    clean = tmp_path / "clean.png"
    remove_capsules(old_bundle, clean)
    assert clean.read_bytes() == host.read_bytes()
    new_bundle = tmp_path / "stable.png"
    embed_images(host, targets, new_bundle, options, target_passwords=passwords)
    new = capsule.inspect_capsules(new_bundle, max_payload_bytes=DEFAULT_MAX_TARGET_BYTES, verify_payload=False)
    assert [r.manifest["version"] for r in new] == [1, 2, 3]
    assert all(r.manifest["software"] == "Twisted Mirror 1.0.0" for r in new)


def test_existing_settings_not_reset_by_stable_release(tmp_path):
    store = SettingsStore(base_dir=tmp_path)
    old_profile = {"schema_version": 2, "grid_reveal_interval_ms": 700,
                   "focused_revealing": True, "target_button_style": "text",
                   "audio_muted": True, "follow_reveal_folders": False}
    store.path.parent.mkdir(parents=True, exist_ok=True)
    store.path.write_text(json.dumps(old_profile), encoding="utf-8")
    before = store.path.read_bytes()
    settings = store.load()
    assert settings.schema_version == 2
    assert settings.grid_reveal_interval_ms == 700
    assert settings.focused_revealing and settings.audio_muted
    assert settings.target_button_style == "text" and not settings.follow_reveal_folders
    assert store.path.read_bytes() == before
