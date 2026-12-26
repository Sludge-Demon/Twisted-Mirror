# Windows Setup acceptance checklist

Use a disposable Windows x64 environment or a fresh test profile for installation
and removal checks. A successful Linux source test or synthetic NSIS compile does
not substitute for this native test.

## Build and validate the source distribution

1. Install NSIS 3 on the build machine (not the installation target).
2. From the project root, check the two Windows-sensitive viewport cases:
   ```powershell
   & '.\.venv-build\Scripts\python.exe' -m pytest -q 'tests/test_grid_viewport.py'
   ```
   If the build environment does not exist yet, use the usual Windows standalone
   builder to create it. The installer builder runs the full source suite on a
   fresh standalone build and does not skip the corrected filesystem deadlines.
3. Build Setup:
   ```powershell
   & '.\scripts\build_installer.bat'
   ```
4. Check the printed setup filename and its matching SHA-256 file. Inspect its
   Windows Properties > Details version. It should report 1.0.0.

## Clean installation

1. Copy only the Setup executable and synthetic media/HOST fixtures into a clean
   offline Windows x64 environment. Do not copy the development Python/Qt tree.
2. Run Setup. Accept the normal UAC elevation for installation. The default path
   is the native Program Files directory under Twisted Mirror (normally
   `C:\Program Files\Twisted Mirror`). Try a separate managed custom folder
   containing spaces in another test, not the existing portable folder.
3. Verify the app appears in Windows Settings > Apps and in the Start Menu.
   The desktop shortcut should exist only if that component was selected.
4. Launch from the Start Menu in the normal desktop session, not from an elevated
   console. Confirm that the Reference says 1.0.0. Open a synthetic PNG HOST,
   reveal an image, and play a synthetic audio or video target using the real
   Qt Multimedia GUI. This exercises the installed QML and runtime dependencies.
5. Check the installed executable version and smoke test (adjust path for a custom
   destination; run from a normal PowerShell window):
   ```powershell
   $app = Join-Path $env:ProgramFiles 'Twisted Mirror\TwistedMirror.exe'
   & $app --cli --version
   & $app --smoke-test
   ```
   The smoke test isolates its own preferences. The regular GUI should use
   `%APPDATA%\TwistedMirror\settings.json`.

## Repair, data retention and removal

1. In the disposable environment, set a distinctive application preference, such
   as a Grid reveal interval of 0.7 seconds, and close the app normally.
2. Place an unrelated sentinel text file in the disposable installation directory.
   Retain a copy and hash. Do not choose an actual user-data directory for this test.
3. Run the same Setup again to repair/reinstall the registered payload. Confirm
   the sentinel is unchanged, and the same preference is still active after launch.
4. Close the app and uninstall through Windows Settings > Apps. The installed
   files, owned shortcuts and registration should disappear; the sentinel and
   AppData preferences should remain. A nonempty install folder containing
   the sentinel should remain as well.
5. Check that installing into an arbitrary existing portable directory with a
   conflicting file is refused, rather than silently overwritten. A portable
   executable is not a registered installer upgrade.
6. Reinstall and confirm the existing AppData preferences are still recognized.
   A separate old adjacent portable settings file in another folder is not
   silently copied or removed by Setup.

If an operation fails, save the exact log and identify the step. Do not bypass
the build tests or delete real user files to force installation.
