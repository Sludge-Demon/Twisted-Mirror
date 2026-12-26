# Building Twisted Mirror 1.0.0 packages

Build on each target operating system. PySide/Nuitka builds are not portable
across Windows and Linux.

## Windows x64

From PowerShell:

```powershell
scripts\build_windows.ps1
```

The script creates an isolated build environment, runs the tests, and emits the
fully offline portable executable `release\windows-x64\TwistedMirror.exe`.
The executable uses per-user AppData settings by default; use --portable to explicitly keep the settings alongside it. The executable embeds the multi-resolution TM application icon; Windows may
retain an older icon in Explorer's cache after replacing a same-named build.
Pass `-Standalone` only when a portable directory is preferred over one file.

The equivalent Command Prompt wrapper is `scripts\build_windows.bat`. Build on
Windows; the Windows executable cannot be cross-compiled by the Linux script.
Both launchers resolve the project from the builder's own file location, so they
can be started from another working directory and from paths containing spaces,
parentheses, brackets, `+`, or `@`. The first output line reports the resolved
project root and stops with a concrete error if `pyproject.toml` is not there.

## Optional Windows Setup (x64)

Install [NSIS](https://nsis.sourceforge.io/Download) on the Windows build machine. The NSIS compiler is used only to create Setup; the installed application requires neither it nor Python. Run the independent builder:

```powershell
scripts\build_installer.ps1
```

Or double-click `scripts\build_installer.bat`. The builder runs the existing standalone
workflow, including the complete source tests and compiled smoke test, then
validates and packages the full standalone payload. It publishes the offline
`release\windows-x64\TwistedMirror-1.0.0-Setup-x64.exe` and checksum. The one-file builder remains unchanged.

```powershell
# Optional: specify the NSIS compiler explicitly if it is not discovered.
scripts\build_installer.ps1 -MakeNsisPath 'C:\Program Files (x86)\NSIS\makensis.exe'

# Optional: use a known-current standalone artifact without recompiling it.
scripts\build_installer.ps1 -ReuseStandalone
```

Compiler discovery checks PATH and the standard Program Files NSIS locations.
For an installer-only correction when the application source has not changed,
`-ReuseStandalone` avoids a full recompilation. The Setup compiler now emits the
actual uncompressed payload estimate in the required section and accepts a valid
new Program Files destination without requiring it to exist first.

Reuse is explicit; it requires the existing standalone executable and its
builder-generated checksum, verifies its CLI version, smoke-tests it, and
validates a complete x64 payload. Rebuild instead after source changes.
The two build-time installer validation sources are in `installer/`.
A [native Windows acceptance checklist](installer/ACCEPTANCE.md) explains
how to check clean offline install, runtime media playback, preferences,
unrelated-file retention, and reinstall/uninstall.

Setup uses the native x64 Program Files directory (normally `C:\Program Files\Twisted Mirror`) by default, requests administrator elevation, registers an all-users uninstall entry and Start Menu shortcut, and offers an optional desktop shortcut. The installed app itself launches normally without elevation. Settings remain in the active user's AppData, even if Setup was run using an administrator account. Setup never copies settings from an unrelated portable directory, downloads runtime dependencies, changes PATH or changes file associations.

The setup registers a stable product identity and tracks the files it owns. Reinstalling the same version and payload path set is supported. If an updated package changes that version or path set, uninstall the registered previous version first rather than attempting to remove unknown files; the uninstaller retains user files and settings. The installer refuses unmanaged file collisions. Close the application normally before install/reinstall/uninstall.

## Linux x86-64

```bash
scripts/build_linux.sh
```

The default output is the fully offline executable
`release/linux-x86_64/TwistedMirror`. It bundles Python, Qt, QML/Qt PDF, image plugins,
the FFmpeg multimedia backend, the EGL dispatcher, available XCB helpers, and both MP3
assets. The bundled pypdf backend handles PDF hosts and is separate from the Qt PDF viewer. The build host needs `patchelf` and `libEGL.so.1`; on Ubuntu/Debian use
`sudo apt install patchelf libegl1`. Build on the oldest glibc-based
distribution you intend to support, then test on X11 and Wayland. Pass
`--standalone` only when a portable directory is preferred over one file.

Both executable build scripts show five visible phases, stop on failure, smoke-test the
compiled GUI and CLI, write a SHA-256 checksum, use an isolated `.venv-build`,
and may be run repeatedly. The first build downloads dependencies; the resulting
executable requires neither a network connection nor a Python installation.
The source checkout remains directly runnable through the scripts named
`run_windows.bat` and `run_linux.sh`.

## Release verification

Before distribution:

1. Run `python -m pytest`.
2. Launch the packaged GUI without Python installed on the test machine.
3. Round-trip both profiles with representative image, text/RTF, EPUB/FB2, PDF/DjVu, audio, and MP4 targets.
4. Verify encrypted and unencrypted capsules.
5. Confirm crack and fade playback with the packaged multimedia backend.
6. Open generated hosts in multiple browsers and image viewers.
7. Verify that removing all capsules reproduces the original host hash.
8. Exercise Grid wheel scrolling, retained scroll/selection, Ctrl toggles, Shift ranges,
   counted bulk context actions, and selection-scoped protection/extraction/removal.
9. Exercise selection-scoped Unlock, mixed password groups, automatic deselection, shared-slot background unlocking, Reveal/Hide, reset keys, lazy sibling decoding, and no-prompt extraction after reveal.
10. Run Reveal All and interrupt it during both decoding and an inter-item delay. Verify Grid card animations/sound/scrolling, Focus countdown cancellation, and random effects.
11. Add/edit metadata and confirm the original IDAT byte stream is unchanged.
12. Test both output-folder preferences and atomic in-place removal with one and several surviving capsules.
13. Open text/RTF and EPUB/FB2 internally, save an edited plain-text copy, and hand each kind to the operating system default application.
14. Exercise internal audio play/pause, stop, seek, volume, mute, and external player fallback with MP3, Ogg/Opus, WAV, FLAC, and M4A fixtures.
15. Verify both icon and responsive text-button Target action modes at minimum, default, and maximized window widths.
16. Exercise PDF clipping under the toolbar/status bar, page navigation, fit-width/fit-page/actual-size, search, rotation, document passwords, and external fallback.
17. Exercise MP4 Grid/focus thumbnail generation plus playback, seeking, mute/volume, playback speed, full screen, and external fallback using H.264/AAC fixtures.
18. Test a payload larger than available free RAM and confirm embed, reveal, verification, and extraction remain file-backed.
19. Round-trip all eight HOST formats, including PNG, animated WebP/GIF, progressive JPEG, native FLAC, MP4 with seeking, MKV, and PDF with an unrelated attachment. The optional FFmpeg-based fixture tests need `ffmpeg` on PATH.
20. Save metadata to a new file, remove the capsules, and check that metadata edits remain. Confirm signed/password-encrypted PDFs and unsupported MP4 layouts are not offered unsafe edits. Check archive/office external-open isolation and generic extraction.
21. On Windows in the packaged app, run Play → Lock → Unlock → Reveal → Play repeatedly with protected MP3 and MP4 fixtures. Check Clear HOST during playback and ensure no WinError 32 and a fresh session path each time.
22. Exercise TARGET folders, drag to/from nested folders, embedded layout round trips and legacy sidecar migration, Ctrl+X/V and Ctrl+Z/Y. Compare HOST SHA-256 before and after organization. Verify duplicate Save As with protected and plaintext targets.
23. Set a custom color scheme via HEX and HSV, cancel and apply, verify persistence and checkmark/border independence. Reopen metadata with no manually set QT_QUICK_CONTROLS_STYLE; Basic is explicitly configured by the entry point.
24. Import a nested TARGET directory containing mixed supported file types, sibling files with identical basenames, and empty subfolders; verify the pending Grid, recursive selection, and extracted directory tree after reopening the embedded HOST. Test append and replace as well as a fresh HOST.
25. Navigate hidden unlocked capsules in Focus using both arrows. Confirm locked items remain locked and leaving Focus during decoding cannot reopen it.
26. Open the color scheme editor at minimum and high-DPI sizes and verify all ten named presets, preview, Cancel and persistence. Confirm the new default ten-second autosave interval with a fresh settings file.
27. Verify Grid reveal defaults and 0.1-second decimal input at normal and fallback font metrics; ensure existing fine-grained stored intervals and folder-follow choices survive.
28. Customize all toolbar command positions; save, reopen, restart, cancel and restore defaults. Confirm anchored Add Files/Open Targets menus and 12 visible commands at minimum and high-DPI widths.
29. Test Reveal with unlocks on and off, one/multiple shared-slot matches, partial password matches and failed passwords, automatic Grid/Focus settings, interrupt and extraction-first unlock. No temporary preview should appear merely from a failed authentication.
30. Verify new per-user settings, first-run adjacent migration, pre-existing per-user preferences, malformed files, explicit portable mode, safe temporary writes and isolated smoke-test preferences.
31. Verify version 1.0.0 consistently in the application Reference, CLI, executable resource fields, producer metadata on new HOSTs, and Setup/Apps registration. Reopen existing development 1.8.6 HOSTs and settings without version-based resets.
32. On a clean offline Windows x64 system or disposable Windows profile, use the installer to install in the default Program Files path and a custom managed directory with spaces. Launch from the Start Menu shortcut, exercise the actual QML UI, load a synthetic HOST, and play a synthetic media clip. Verify no Python or development environment was needed. Check default and optional desktop shortcuts.
33. Reinstall the same payload and uninstall with a distinctive existing AppData profile and an unrelated sentinel file in the install directory. Both must survive. Verify installed app files and registered shortcuts/Apps entry are removed; ensure Setup rejects arbitrary file collisions and does not kill a running app.
34. The rev3 long-grid test uses bounded 180-second asynchronous filesystem deadlines with short GUI-only deadlines. Keep both scale cases; if Windows verification fails, run the targeted viewport tests before repeating the entire compile.