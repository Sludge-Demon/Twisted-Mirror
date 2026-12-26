# Twisted Mirror 1.0.0

**Offline file encapsulation, encryption and media viewing for Windows and Linux.**

Twisted Mirror embeds files inside existing image, audio, video and PDF containers without re-encoding the host media. Embedded files (capsules) can be organized, password-protected, previewed, extracted or removed individually. Extraction restores the original file bytes.

## Download

### Windows x64 / Linux x86_64

<table align="center">
  <tr>
    <th><a href="https://github.com/Sludge-Demon/Twisted-Mirror/releases/download/v1.0.0/TwistedMirror-1.0.0-Setup-x64.exe">⬇ Windows Setup</a></th>
    <th><a href="https://github.com/Sludge-Demon/Twisted-Mirror/releases/download/v1.0.0/TwistedMirror.exe">⬇ Windows Portable</a></th>
    <th><a href="https://github.com/Sludge-Demon/Twisted-Mirror/releases/download/v1.0.0/TwistedMirror">⬇ Linux Standalone</a></th>
  </tr>
  <tr>
    <td align="center">Offline installer</td>
    <td align="center">Standalone executable</td>
    <td align="center">Standalone executable</td>
  </tr>
</table>

The default installation location is `C:\Program Files\Twisted Mirror`. Both versions run offline without Python.

![Twisted Mirror TARGET grid](docs/grid-1.0.0.png)

## Features

- **Multi-format hosts:** PNG/APNG, WebP, JPEG, GIF89a, native FLAC, MP4/M4V, Matroska/MKV and PDF.
- **Flexible targets:** images, documents, e-books, audio, video, archives and arbitrary files.
- **Password protection:** optional AES-256-GCM encryption with Argon2id password-based key derivation; individual and shared password groups.
- **Built-in viewers:** image, text, e-book, PDF, audio and video previews, subject to decoder support.
- **File management:** nested folders, drag-and-drop, batch operations, sorting and persistent layouts stored within the host.
- **Reveal controls:** independent unlocking and revealing, configurable animations, timed sequences and focused navigation.
- **Metadata tools:** inspect and edit supported native metadata fields and inspect individual capsule records.
- **Customizable interface:** ten color schemes, configurable shortcuts and toolbar ordering.
- **Command line:** embed, inspect, verify, extract and remove capsules from scripts.
- **Integrity verification:** verified writes, byte-exact extraction and restoration of the original host on supported removal paths.

**Interface screenshots:** [Mixed-media Grid](docs/mixed-media-grid-1.0.0.png) · [Document viewer](docs/document-viewer-1.0.0.png) · [Folder import](docs/pending-folder-import-1.0.0.png) · [Toolbar editor](docs/toolbar-order-1.0.0.png) · [Interface settings](docs/settings-interface-1.0.0.png) · [Privacy settings](docs/settings-privacy-1.0.0.png)

## Installation and settings

On Windows, run Setup or launch the portable executable directly. For Linux x86_64, download the standalone `TwistedMirror` file. Open a terminal in the download directory and run:

```bash
chmod +x TwistedMirror
./TwistedMirror
```

No installation or Python environment is required.

Settings are stored per user by default. For a portable copy in a writable directory, launch with `--portable` to store settings beside the executable instead.

## Quick start

1. Open a supported file using **Open Host**.
2. Add files or folders using **Open Targets** or **Add Files**.
3. Assign passwords if desired and select **Embed**.
4. Open the resulting host to unlock, reveal, extract or remove capsules.

> [!IMPORTANT]
> Capsules are stored in native container records, not concealed in pixels. Other software can detect or remove them. Online services and media editors may discard metadata; transfer hosts as original files or inside archives. Keep backups and remember your passwords.

## Run or build from source

Python 3.10+ is required. Run `scripts/run_windows.bat` on Windows or `scripts/run_linux.sh` on Linux.

To build a portable executable, use `scripts/build_windows.bat` or `scripts/build_linux.sh`. To create the Windows installer, install NSIS on the build machine and run `scripts/build_installer.bat`.

See [Building](BUILDING.md) for requirements and packaging instructions, [Storage format](FORMAT.md) for technical details.

## License

Source code: [MIT](LICENSE). See [Third-party notices](THIRD_PARTY_NOTICES.md) for dependency licenses.
