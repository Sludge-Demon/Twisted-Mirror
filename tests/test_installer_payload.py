"""Portable setup generation tests; compile with real NSIS when available."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
import struct
import subprocess
import sys

import pytest

PROJECT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("prepare_payload", PROJECT / "installer/prepare_payload.py")
payload = importlib.util.module_from_spec(spec)
assert spec.loader
spec.loader.exec_module(payload)


def fake_pe(path, machine=0x8664):
    data = bytearray(256)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 128)
    data[128:132] = b"PE\0\0"
    struct.pack_into("<H", data, 132, machine)
    path.write_bytes(data)


def fixture_dist(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    fake_pe(dist / "TwistedMirror.exe")
    for filename in (
        "python312.dll", "Qt6Core.dll", "Qt6Gui.dll", "Qt6Qml.dll", "Qt6Quick.dll",
        "Qt6Multimedia.dll", "Qt6Pdf.dll", "PySide6/qt-plugins/platforms/qwindows.dll",
        "twisted_mirror/qml/Main.qml", "twisted_mirror/qml/AppearanceDialog.qml",
        "twisted_mirror/assets/glass-crack.mp3", "twisted_mirror/assets/whoosh.mp3",
        "Other data/Additional.dll",
    ):
        file = dist / filename
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(filename.encode())
    (dist / "settings.json").write_text('{"portable":"keep"}')
    (dist / "TwistedMirror.exe.sha256").write_text("builder-only")
    (dist / "Empty folder").mkdir()
    return dist, payload.sha256(dist / "TwistedMirror.exe")


def test_payload_exact_ownership_and_repair_identity(tmp_path):
    dist, digest = fixture_dist(tmp_path)
    stage = tmp_path / "staging"
    manifest = payload.prepare(dist, stage, PROJECT, "1.0.0", digest, wheel_notices=False)
    assert manifest["version"] == "1.0.0"
    data = json.loads((stage / "payload/install-manifest.json").read_text())
    assert data == manifest
    installed_files = {entry["path"] for entry in manifest["files"]}
    source_files = {file.relative_to(dist).as_posix() for file in dist.rglob("*") if file.is_file()}
    assert installed_files == (source_files - {"settings.json", "TwistedMirror.exe.sha256"}) | {
        "licenses/LICENSE", "licenses/THIRD_PARTY_NOTICES.md",
        "licenses/GPL-2", "licenses/GPL-3", "licenses/LGPL-2.1", "licenses/LGPL-3",
    }
    assert manifest["installation_generated_files"] == ["install-manifest.json", "Uninstall.exe"]
    assert "Empty folder" in manifest["directories"]
    assert (dist / "settings.json").read_text() == '{"portable":"keep"}'
    for entry in manifest["files"]:
        actual = stage / "payload" / entry["path"]
        assert hashlib.sha256(actual.read_bytes()).hexdigest() == entry["sha256"]
        assert actual.stat().st_size == entry["size"]
    generated = (stage / "payload.nsh").read_text(encoding="utf-8-sig")
    expected_kib = 256 + sum((p.stat().st_size + 1023) // 1024
                             for p in (stage / "payload").rglob("*") if p.is_file())
    assert f"!define TM_REQUIRED_KIB {expected_kib}" in generated
    assert "Call un.DeleteOwnedFile" in generated
    assert "RMDir /r" not in generated and "Delete *" not in generated
    assert "settings.json" not in generated and "TwistedMirror.exe.sha256" not in generated
    assert 'File "/oname=Additional.dll"' in generated
    assert 'Push "$INSTDIR\\Other data\\Additional.dll"' in generated
    (dist / "Other data/Additional.dll").write_bytes(b"new implementation")
    repair = payload.prepare(dist, tmp_path / "repair", PROJECT, "1.0.0", digest, wheel_notices=False)
    assert repair["ownership_id"] == data["ownership_id"]
    (dist / "Added.dll").write_bytes(b"new payload path")
    update = payload.prepare(dist, tmp_path / "update", PROJECT, "1.0.0", digest, wheel_notices=False)
    assert update["ownership_id"] != data["ownership_id"]


@pytest.mark.parametrize("filename", ["CON.txt", "NUL", "COM1.dll", "trailing.", "trailing ",
                                        "a:b", "a?b", "a*b", "bad$var", "..", "ctl\x01"])
def test_unsafe_windows_components(filename):
    with pytest.raises(ValueError, match="Unsafe Windows"):
        payload.validate_component(filename)


def test_missing_dll_bad_checksum_architecture_and_version(tmp_path):
    dist, digest = fixture_dist(tmp_path)
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        payload.validate_payload(dist, "0"*64)
    with pytest.raises(ValueError, match="Invalid application version"):
        payload.prepare(dist, tmp_path / "stage", PROJECT, "1.0.0-rc", digest, wheel_notices=False)
    fake_pe(dist / "TwistedMirror.exe", 0x14C)
    with pytest.raises(ValueError, match="x86-64"):
        payload.validate_payload(dist, payload.sha256(dist / "TwistedMirror.exe"))
    fake_pe(dist / "TwistedMirror.exe")
    (dist / "Qt6Core.dll").unlink()
    with pytest.raises(ValueError, match="missing: qt6core.dll"):
        payload.validate_payload(dist, digest)


def test_required_space_uses_uncompressed_payload_bytes(tmp_path):
    dist, digest = fixture_dist(tmp_path)
    (dist / "large-data.bin").write_bytes(b"\0" * (2 * 1024 * 1024 + 17))
    stage = tmp_path / "stage"
    payload.prepare(dist, stage, PROJECT, "1.0.0", digest, wheel_notices=False)
    generated = (stage / "payload.nsh").read_text(encoding="utf-8-sig")
    estimate = next(int(line.split()[-1]) for line in generated.splitlines()
                    if line.startswith("!define TM_REQUIRED_KIB "))
    assert estimate >= 2049 + 256


def test_reserved_path_rejected_and_stage_must_be_new(tmp_path):
    dist, digest = fixture_dist(tmp_path)
    (dist / "Uninstall.exe").write_bytes(b"unrelated file")
    with pytest.raises(ValueError, match="collides"):
        payload.validate_payload(dist, digest)
    (dist / "Uninstall.exe").unlink()
    stage = tmp_path / "stage"
    stage.mkdir()
    sentinel = stage / "unrelated"
    sentinel.write_bytes(b"keep")
    with pytest.raises(ValueError, match="Stage must be new"):
        payload.prepare(dist, stage, PROJECT, "1.0.0", digest, wheel_notices=False)
    assert sentinel.read_bytes() == b"keep"


def test_payload_rejects_reparse_or_link_without_requiring_symlink_privilege(tmp_path, monkeypatch):
    dist, digest = fixture_dist(tmp_path)
    # Exercise reparse detection independently of Windows developer mode.
    from types import SimpleNamespace
    original = Path.lstat
    candidate = dist / "Qt6Core.dll"
    def reparse(path, *args, **kwargs):
        real = original(path, *args, **kwargs)
        if path == candidate:
            return SimpleNamespace(st_mode=real.st_mode, st_file_attributes=0x400)
        return real
    monkeypatch.setattr(Path, "lstat", reparse)
    with pytest.raises(ValueError, match="Link or reparse"):
        payload.validate_payload(dist, digest)


def test_installer_machine_policy_is_explicit():
    text = (PROJECT / "installer/TwistedMirror.nsi").read_text()
    assert 'InstallDir "$PROGRAMFILES64\\Twisted Mirror"' in text
    assert "RequestExecutionLevel admin" in text and "SetRegView 64" in text
    assert "SetShellVarContext all" in text and "HKLM" in text
    assert "GetFileAttributesW" in text and "GetFileInformationByHandle" in text
    assert "CreateFileW" in text and "CheckDirectoryTree" in text
    assert "RMDir /r" not in text and "ExecWait" not in text and "ExecShell" not in text
    assert "MUI_FINISHPAGE_RUN" not in text and "APPDATA" in text
    assert "DeleteRegKey HKLM" in text
    required_section = text.split('Section "Twisted Mirror (required)" MainSection', 1)[1].split("SectionEnd", 1)[0]
    assert "AddSize ${TM_REQUIRED_KIB}" in required_section
    assert 'WriteRegDWORD HKLM "${APP_KEY}" "EstimatedSize" ${TM_REQUIRED_KIB}' in text
    builder = (PROJECT / "scripts/build_installer.ps1").read_text()
    assert "-Standalone" in builder and "$ReuseStandalone" in builder
    assert "TwistedMirror-$Version-Setup-x64.exe" in builder
    assert "--smoke-test" in builder and "--cli --version" in builder


def find_nsis():
    compiler = shutil.which("makensis") or shutil.which("makensis.exe")
    if not compiler and sys.platform == "win32":
        import os
        for base in (os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles")):
            if base and (Path(base) / "NSIS/makensis.exe").is_file():
                return str(Path(base) / "NSIS/makensis.exe")
    return compiler


# NSIS is not an application build/runtime dependency. Collect the additional
# real-compiler integration test only on machines with NSIS installed.
NSIS = find_nsis()
if NSIS:
    def test_nsis_real_compile(tmp_path):
        dist, digest = fixture_dist(tmp_path)
        stage = tmp_path / "stage"
        payload.prepare(dist, stage, PROJECT, "1.0.0", digest, wheel_notices=False)
        setup = tmp_path / "synthetic-Setup.exe"
        prefix = "/" if sys.platform == "win32" else "-"
        cmd = [NSIS, prefix+"V2", prefix+f"DPAYLOAD_INCLUDE={stage/'payload.nsh'}",
               prefix+f"DSETUP_OUTPUT={setup}", prefix+f"DSETUP_ICON={PROJECT/'src/twisted_mirror/assets/twisted-mirror.ico'}",
               str(PROJECT / "installer/TwistedMirror.nsi")]
        result = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=120)
        assert result.returncode == 0, result.stdout + result.stderr
        assert setup.is_file() and setup.stat().st_size > 1024
