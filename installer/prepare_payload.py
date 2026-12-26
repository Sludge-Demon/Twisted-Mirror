"""Generate an exact Windows setup ownership list from a validated Nuitka tree.

The script is build-time only. Setup installs the compiled standalone tree,
not this script or a Python environment.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import struct
import sys

EXCLUDED_ROOT = {"settings.json", "twistedmirror.exe.sha256"}
RESERVED_ROOT = {"uninstall.exe", "install-manifest.json", "licenses"}
VERSION_RE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
DEVICE = re.compile(r"^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.I)
FORBIDDEN = frozenset('<>:"/\\|?*$')
REQUIRED_NAMES = {"twistedmirror.exe", "qt6core.dll", "qt6gui.dll", "qt6qml.dll",
                  "qt6quick.dll", "qt6multimedia.dll", "qt6pdf.dll", "qwindows.dll",
                  "main.qml", "appearancedialog.qml", "glass-crack.mp3", "whoosh.mp3"}
LICENSE_NAMES = ("license", "licence", "copying", "notice", "copyright")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def validate_component(part: str) -> None:
    if (not part or part in (".", "..") or part[-1] in ". " or DEVICE.match(part)
            or any(c in FORBIDDEN or ord(c) < 32 or ord(c) == 127 for c in part)):
        raise ValueError(f"Unsafe Windows payload path component: {part!r}")


def check_no_reparse(path: Path) -> None:
    st = path.lstat()
    if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
        raise ValueError(f"Link or reparse point is not a distributable file: {path}")


def pe_x64(path: Path) -> None:
    with path.open("rb") as file:
        header = file.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            raise ValueError("TwistedMirror.exe is not a Windows PE executable.")
        file.seek(struct.unpack_from("<I", header, 60)[0])
        signature = file.read(6)
    if signature != b"PE\0\0\x64\x86":
        raise ValueError("TwistedMirror.exe is not an x86-64 PE executable.")


def tree_entries(root: Path, *, skip_root: set[str] = frozenset()):
    """No following links, NTFS reparse points, or case-colliding names."""
    for ancestor in reversed(root.absolute().parents):
        check_no_reparse(ancestor)
    check_no_reparse(root)
    if not root.is_dir():
        raise ValueError(f"Not a standalone directory: {root}")
    seen = set()
    for current, dirs, files in os.walk(root, followlinks=False):
        current = Path(current)
        dirs.sort(key=str.casefold)
        files.sort(key=str.casefold)
        for name in dirs + files:
            full = current / name
            rel = full.relative_to(root)
            for part in rel.parts:
                validate_component(part)
            check_no_reparse(full)
            folded = rel.as_posix().casefold()
            if folded in seen:
                raise ValueError(f"Case-insensitive Windows path collision: {rel}")
            seen.add(folded)
            if len(rel.parts) == 1 and name.casefold() in skip_root:
                if not full.is_file():
                    raise ValueError(f"Excluded portable state must be a regular file: {rel}")
                continue
            if full.is_dir():
                yield rel, True
            elif full.is_file():
                yield rel, False
            else:
                raise ValueError(f"Not a regular payload file: {rel}")


def validate_payload(root: Path, expected_digest: str) -> list[tuple[Path, bool]]:
    entries = list(tree_entries(root, skip_root=EXCLUDED_ROOT))
    names = {path.name.casefold() for path, isdir in entries if not isdir}
    if not REQUIRED_NAMES <= names:
        raise ValueError("Not a complete standalone distribution; missing: " +
                         ", ".join(sorted(REQUIRED_NAMES - names)))
    if not any(re.fullmatch(r"python3[0-9]+\.dll", n) for n in names):
        raise ValueError("Missing embedded Python runtime DLL.")
    for path, _ in entries:
        if path.parts[0].casefold() in RESERVED_ROOT:
            raise ValueError(f"Standalone distribution collides with setup files: {path}")
    if not re.fullmatch(r"[a-fA-F0-9]{64}", expected_digest):
        raise ValueError("Missing or invalid expected executable SHA-256.")
    exe = root / "TwistedMirror.exe"
    pe_x64(exe)
    if sha256(exe) != expected_digest.lower():
        raise ValueError("Standalone executable SHA-256 mismatch.")
    return entries


def copy_license_notices(root: Path, project: Path, *, wheel_notices: bool = True):
    licenses = root / "licenses"
    licenses.mkdir()
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        shutil.copyfile(project / name, licenses / name)
    # Some Qt/Shiboken wheels declare these licenses but supply no separate
    # license text. Keep the corresponding verbatim FSF texts in every setup.
    for name in ("GPL-2", "GPL-3", "LGPL-2.1", "LGPL-3"):
        shutil.copyfile(project / "installer/licenses" / name, licenses / name)
    # Copy declared license/copyright notices from installed wheels. Nuitka
    # already includes some in its tree; retaining these additional upstream
    # files makes the exact version notices available to installed users.
    if wheel_notices:
        metadata = {}
        runtime_license = Path(sys.base_prefix) / "LICENSE.txt"
        if runtime_license.is_file():
            shutil.copyfile(runtime_license, licenses / "CPython-LICENSE.txt")
        for name in ("PySide6", "PySide6-Essentials", "PySide6-Addons", "shiboken6",
                     "pypdf", "Pillow", "cryptography", "cffi", "pycparser", "Nuitka"):
            try:
                dist = importlib.metadata.distribution(name)
            except importlib.metadata.PackageNotFoundError:
                continue
            metadata[name] = {"version": dist.version, "declared_license":
                              dist.metadata.get("License-Expression") or dist.metadata.get("License")}
            target_dir = licenses / f"{name}-{dist.version}"
            for entry in dist.files or []:
                parts = entry.parts
                if not parts or ".." in parts or not any(
                    part.casefold().startswith(LICENSE_NAMES) for part in parts[-3:]
                ):
                    continue
                actual = Path(dist.locate_file(entry))
                if not actual.is_file():
                    continue
                # Preserve wheel-relative layout so similarly named notices
                # never overwrite one another.
                rel = Path(*parts)
                for part in rel.parts:
                    validate_component(part)
                destination = target_dir / rel
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(actual, destination)
        (licenses / "dependency-versions.json").write_text(
            json.dumps(metadata, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )


def quote_rel(path: Path) -> str:
    return str(PureWindowsPath(path))


def nsis_quote_path(path: Path) -> str:
    # Compiler directive paths may include Unicode and spaces. No $ or quotes
    # in trusted build staging path: fail explicitly rather than mis-expand.
    text = str(path)
    if any(c in text for c in ('"', '$', '\r', '\n')):
        raise ValueError(f"NSIS cannot safely quote staging path: {path}")
    return text


def prepare(dist: Path, stage: Path, project: Path, version: str,
            digest: str, *, wheel_notices: bool = True) -> dict:
    if not VERSION_RE.fullmatch(version):
        raise ValueError(f"Invalid application version: {version}")
    entries = validate_payload(dist, digest)
    if stage.exists():
        raise ValueError(f"Stage must be new: {stage}")
    stage.mkdir(parents=True)
    payload = stage / "payload"
    payload.mkdir()
    for path, isdir in entries:
        dest = payload / path
        if isdir:
            dest.mkdir(parents=True, exist_ok=True)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(dist / path, dest)
    if sha256(payload / "TwistedMirror.exe") != digest.lower():
        raise ValueError("Executable changed during payload staging.")
    copy_license_notices(payload, project, wheel_notices=wheel_notices)
    all_entries = list(tree_entries(payload))
    dirs = sorted((p for p, d in all_entries if d), key=lambda p: (len(p.parts), p.as_posix().casefold()))
    files = sorted((p for p, d in all_entries if not d), key=lambda p: p.as_posix().casefold())
    # Ownership ID describes paths, not file hashes; same version and identical
    # ownership may be repaired, while unknown older lists cannot be deleted.
    owned_files = files + [Path("install-manifest.json"), Path("Uninstall.exe")]
    owned_paths = {"files": [p.as_posix() for p in owned_files], "dirs": [p.as_posix() for p in dirs]}
    owner = hashlib.sha256(json.dumps(owned_paths, sort_keys=True).encode()).hexdigest()
    manifest = {"schema": 1, "version": version, "ownership_id": owner,
                "files": [{"path": p.as_posix(), "sha256": sha256(payload / p),
                           "size": (payload / p).stat().st_size} for p in files],
                "installation_generated_files": ["install-manifest.json", "Uninstall.exe"],
                "directories": [p.as_posix() for p in dirs]}
    (payload / "install-manifest.json").write_text(json.dumps(manifest, indent=2)+"\n", encoding="utf-8")
    files.append(Path("install-manifest.json"))
    # File commands inside an NSIS function do not add to a selectable
    # section's required disk space. Count every staged uncompressed file
    # (rounded to KiB), including the manifest, plus a small uninstaller
    # allowance. The required section adds this size at compile time.
    required_kib = 256 + sum((payload.joinpath(p).stat().st_size + 1023) // 1024 for p in files)
    # NSIS code enumerates literal paths; no wildcard deletion or traversal of
    # user-modifiable manifests at install/uninstall time.
    inc = [f'!define TM_VERSION "{version}"', f'!define TM_OWNER "{owner}"',
           f'!define TM_REQUIRED_KIB {required_kib}']
    for name, prefix in (("PreflightInstall", ""), ("PreflightUninstall", "un.")):
        inc += [f'!macro {name}']
        for p in dirs:
            inc += [f'  Push "$INSTDIR\\{quote_rel(p)}"', f'  Call {prefix}CheckDirectory']
        for p in owned_files:
            inc += [f'  Push "$INSTDIR\\{quote_rel(p)}"', f'  Call {prefix}CheckOwnedFile']
        inc += ['!macroend']
    inc += ['!macro InstallPayload']
    for p in dirs:
        rel = quote_rel(p)
        inc += [f'  Push "$INSTDIR\\{rel}"', '  Call CheckDirectoryTree',
                '  ClearErrors', f'  CreateDirectory "$INSTDIR\\{rel}"', '  !insertmacro CheckWrite']
    for p in files:
        dest = "$INSTDIR" + (f"\\{quote_rel(p.parent)}" if p.parent != Path(".") else "")
        # Check parent again immediately before writing, as well as file target.
        inc += [f'  Push "{dest}"', '  Call CheckDirectoryTree',
                f'  Push "$INSTDIR\\{quote_rel(p)}"', "  Call CheckOwnedFile",
                '  ClearErrors', f'  SetOutPath "{dest}"',
                f'  File "/oname={p.name}" "{nsis_quote_path(payload / p)}"',
                '  !insertmacro CheckWrite']
    inc += ['!macroend', '!macro UninstallPayload']
    for p in files:
        inc += [f'  Push "$INSTDIR\\{quote_rel(p)}"', '  Call un.DeleteOwnedFile']
    inc += ['!macroend', '!macro RemoveOwnedDirs']
    for p in reversed(dirs):
        inc += [f'  Push "$INSTDIR\\{quote_rel(p)}"', '  Call un.CheckDirectoryTree',
                f'  RMDir "$INSTDIR\\{quote_rel(p)}"']
    inc += ['!macroend']
    (stage / "payload.nsh").write_text("\n".join(inc)+"\n", encoding="utf-8-sig")
    return manifest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, required=True)
    parser.add_argument("--stage", type=Path, required=True)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--sha256", required=True)
    args = parser.parse_args()
    manifest = prepare(args.dist, args.stage, args.project, args.version, args.sha256)
    payload_bytes = sum(entry["size"] for entry in manifest["files"])
    print(f"Prepared {len(manifest['files'])} owned files for {args.version} "
          f"({payload_bytes / (1024 * 1024):.1f} MiB uncompressed).")


if __name__ == "__main__":
    main()
