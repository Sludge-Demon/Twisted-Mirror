from __future__ import annotations

import json
import math
import os
import re
import sys
import stat
import tempfile
import threading
import time
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

from .constants import (
    DEFAULT_CHUNK_TEXT_BYTES,
    DEFAULT_MAX_TARGET_BYTES,
    MAX_CHUNK_TEXT_BYTES,
    MIN_CHUNK_TEXT_BYTES,
    PRIVATE_PROFILE,
    STANDARD_PROFILE,
)


DEFAULT_RIGHT_CLICK_COOLDOWN_MS = 500
MAX_RIGHT_CLICK_COOLDOWN_MS = 10_000
RIGHT_CLICK_COOLDOWN_STEP_MS = 100


def normalize_right_click_cooldown_ms(value: Any) -> int:
    """Use the Interface control's 0–10 s range and tenth-second precision.

    Invalid data in this newly introduced field must not discard unrelated
    saved preferences when reading an older or manually edited settings file.
    """
    try:
        milliseconds = float(value)
        if isinstance(value, bool) or not math.isfinite(milliseconds):
            raise ValueError("Invalid right-click cooldown.")
    except (TypeError, ValueError, OverflowError):
        return DEFAULT_RIGHT_CLICK_COOLDOWN_MS
    bounded = max(0, min(MAX_RIGHT_CLICK_COOLDOWN_MS, milliseconds))
    return (math.floor(bounded / RIGHT_CLICK_COOLDOWN_STEP_MS + 0.5)
            * RIGHT_CLICK_COOLDOWN_STEP_MS)


DEFAULT_SHORTCUTS: dict[str, str] = {
    "select_all": "Ctrl+A",
    "deselect_all": "Ctrl+Shift+A",
    "toggle_selection": "Space",
    "focus_current": "Return",
    "return_grid": "Escape",
    "previous_target": "Left",
    "next_target": "Right",
    "first_target": "Home",
    "last_target": "End",
    "grid_page_up": "PgUp",
    "grid_page_down": "PgDown",
    "reveal_hide": "Ctrl+R",
    "unlock_panel": "Ctrl+U",
    "reveal_all": "Ctrl+Shift+R",
    "extract_selected": "Ctrl+E",
    "locate_metadata": "Ctrl+I",
    "remove_selected": "Delete",
    "rename_folder": "F2",
    "open_folder": "Ctrl+Return",
    "dissolve_folder": "Ctrl+Shift+Delete",
    "move_earlier": "Alt+Left",
    "move_later": "Alt+Right",

    "layout_cut": "Ctrl+X",
    "layout_copy": "Ctrl+C",
    "layout_paste": "Ctrl+V",
    "layout_undo": "Ctrl+Z",
    "layout_redo": "Ctrl+Y",
    "layout_save": "Ctrl+S",
    "new_folder": "Ctrl+Shift+N",
    "parent_folder": "Alt+Up",
    "move_folder": "Ctrl+Shift+M",

}


DEFAULT_TOOLBAR_ORDER = (
    "add_files", "open_host", "open_targets", "save_layout", "embed",
    "lock_panel", "extract_all", "remove_all", "verify", "manifest",
    "edit_metadata", "settings",
)


def normalize_toolbar_order(value: Any) -> list[str]:
    # Preserve the user's relative order across additions/removals of commands.
    ordered: list[str] = []
    if isinstance(value, (list, tuple)):
        for command in value:
            if isinstance(command, str) and command in DEFAULT_TOOLBAR_ORDER and command not in ordered:
                ordered.append(command)
    return ordered + [command for command in DEFAULT_TOOLBAR_ORDER if command not in ordered]


DEFAULT_COLORS = {
    "background": "#111419", "panel": "#191e26", "raised": "#222936",
    "line": "#394354", "text": "#e8edf5", "muted": "#9da8b8",
    "accent": "#8da7ff", "selection": "#8da7ff", "check": "#8da7ff",
}


@dataclass
class AppSettings:
    schema_version: int = 2
    profile: str = STANDARD_PROFILE
    chunk_text_bytes: int = DEFAULT_CHUNK_TEXT_BYTES
    compression: str = "auto"
    max_target_mib: int = DEFAULT_MAX_TARGET_BYTES // (1024 * 1024)
    verify_after_write: bool = False
    encryption_enabled: bool = True
    hide_encrypted_details: bool = True
    animation_style: str = "fade"
    animation_duration_ms: int = 1000
    random_animation: bool = True
    master_sound_enabled: bool = True
    crack_sound_enabled: bool = True
    crack_volume: int = 75
    whoosh_sound_enabled: bool = True
    whoosh_volume: int = 50
    audio_volume: int = 72
    audio_muted: bool = False
    toolbar_order: list[str] = field(default_factory=lambda: list(DEFAULT_TOOLBAR_ORDER))
    target_button_style: str = "icons"
    right_click_cooldown_ms: int = DEFAULT_RIGHT_CLICK_COOLDOWN_MS
    gradual_reveal: bool = True
    grid_reveal_interval_ms: int = 500
    follow_reveal_folders: bool = True
    layout_save_mode: str = "smart"  # smart: automatic for small/fast hosts
    layout_autosave_delay_ms: int = 10000
    focused_revealing: bool = True
    focused_reveal_interval_ms: int = 5000
    auto_reveal_unencrypted: bool = False
    reveal_with_unlocks: bool = True
    shortcut_bindings: dict[str, str] = field(
        default_factory=lambda: dict(DEFAULT_SHORTCUTS)
    )
    theme: str = "dark"
    appearance_colors: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_COLORS))
    embedded_output_folder: str = ""
    extracted_output_folder: str = ""
    rewrite_original_on_removal: bool = True
    window_width: int = 1280
    window_height: int = 840
    window_x: int = -1
    window_y: int = -1
    split_ratio: float = 0.5
    metadata_window_width: int = 1120
    metadata_window_height: int = 720

    @property
    def max_target_bytes(self) -> int:
        return self.max_target_mib * 1024 * 1024

    def validate(self) -> None:
        self.schema_version = max(1, int(self.schema_version))
        # A missing preference uses the new default; an invalid explicit
        # privacy preference must not unexpectedly expose decoded content.
        if not isinstance(self.reveal_with_unlocks, bool):
            self.reveal_with_unlocks = False
        if self.profile not in (STANDARD_PROFILE, PRIVATE_PROFILE):
            raise ValueError("Unsupported storage profile.")
        if not MIN_CHUNK_TEXT_BYTES <= self.chunk_text_bytes <= MAX_CHUNK_TEXT_BYTES:
            raise ValueError("Chunk size must be between 64 KiB and 1 MiB.")
        self.chunk_text_bytes -= self.chunk_text_bytes % 4
        if self.compression not in {"auto", "always", "never"}:
            raise ValueError("Unsupported compression choice.")
        if not 16 <= self.max_target_mib <= 4096:
            raise ValueError("Target limit must be between 16 MiB and 4096 MiB.")
        if self.animation_style not in {"crack", "fade", "none"}:
            raise ValueError("Unsupported reveal animation.")
        self.animation_duration_ms = max(0, min(3000, int(self.animation_duration_ms)))
        self.grid_reveal_interval_ms = max(
            0, min(60000, int(self.grid_reveal_interval_ms))
        )
        if self.layout_save_mode not in {"smart","manual","auto"}:
            raise ValueError("Unsupported TARGET layout save mode.")
        self.layout_autosave_delay_ms=max(1000,min(60000,int(self.layout_autosave_delay_ms)))
        self.focused_reveal_interval_ms = max(
            0, min(60000, int(self.focused_reveal_interval_ms))
        )
        self.crack_volume = max(0, min(100, int(self.crack_volume)))
        self.whoosh_volume = max(0, min(100, int(self.whoosh_volume)))
        self.audio_volume = max(0, min(100, int(self.audio_volume)))
        self.right_click_cooldown_ms = normalize_right_click_cooldown_ms(
            self.right_click_cooldown_ms
        )
        self.toolbar_order = normalize_toolbar_order(self.toolbar_order)
        if self.target_button_style not in {"icons", "text"}:
            raise ValueError("Unsupported TARGET button style.")
        if not isinstance(self.shortcut_bindings, dict):
            raise ValueError("Shortcut bindings must be a mapping.")
        normalized_shortcuts = dict(DEFAULT_SHORTCUTS)
        for action, value in self.shortcut_bindings.items():
            if action not in DEFAULT_SHORTCUTS:
                continue
            if not isinstance(value, str):
                raise ValueError(f"Shortcut for {action} must be text.")
            normalized_shortcuts[action] = value.strip()
        # Updating older settings must not reset preferences if Ctrl+S was
        # already explicitly assigned to another command before layout_save existed.
        if "layout_save" not in self.shortcut_bindings and any(
            key!="layout_save" and value.casefold()=="ctrl+s"
            for key,value in normalized_shortcuts.items()
        ):
            normalized_shortcuts["layout_save"]=""
        assigned = [
            value.casefold() for value in normalized_shortcuts.values() if value
        ]
        if len(assigned) != len(set(assigned)):
            raise ValueError("Two actions cannot use the same shortcut.")
        self.shortcut_bindings = normalized_shortcuts
        if not isinstance(self.appearance_colors, dict):
            raise ValueError("Color scheme must be a mapping.")
        colors = dict(DEFAULT_COLORS)
        for key, value in self.appearance_colors.items():
            if key not in colors:
                continue
            if not isinstance(value, str) or not re.fullmatch(r"#[0-9A-Fa-f]{6}", value):
                raise ValueError(f"Invalid HEX color for {key}. Use #RRGGBB.")
            colors[key] = value.lower()
        self.appearance_colors = colors
        if self.theme not in {"dark", "light", "system"}:
            raise ValueError("Unsupported theme.")
        for attribute in ("embedded_output_folder", "extracted_output_folder"):
            value = str(getattr(self, attribute)).strip()
            if not value:
                setattr(self, attribute, "")
                continue
            folder = Path(value).expanduser()
            if not folder.is_absolute():
                raise ValueError("Output folders must use absolute paths.")
            setattr(self, attribute, str(folder.resolve()))
        self.window_width = max(980, min(7680, int(self.window_width)))
        self.window_height = max(680, min(4320, int(self.window_height)))
        self.window_x = int(self.window_x)
        self.window_y = int(self.window_y)
        self.split_ratio = max(0.2, min(0.8, float(self.split_ratio)))
        self.metadata_window_width = max(760, min(7680, int(self.metadata_window_width)))
        self.metadata_window_height = max(520, min(4320, int(self.metadata_window_height)))

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_mapping(cls, value: dict[str, Any]) -> AppSettings:
        migrated = dict(value)
        legacy_output = str(migrated.get("default_output_folder", "")).strip()
        if legacy_output:
            migrated.setdefault("embedded_output_folder", legacy_output)
            migrated.setdefault("extracted_output_folder", legacy_output)
        allowed = {item.name for item in fields(cls)}
        settings = cls(
            **{key: item for key, item in migrated.items() if key in allowed}
        )
        settings.validate()
        return settings


# Windows may temporarily refuse an atomic rename while another instance,
# antivirus scanner, or indexer has the destination open. Serialize in-process
# replacements and retry sharing/access/lock errors across processes. The
# finite schedule totals less than 1.6 seconds; permanent errors still surface.
_SETTINGS_REPLACE_LOCK = threading.Lock()
_SETTINGS_RETRY_DELAYS = (0.01, 0.02, 0.04, 0.08, 0.16, 0.25, 0.25, 0.25, 0.25, 0.25)
_WINDOWS_SHARING_ERRORS = frozenset({5, 32, 33})


def _retry_windows_sharing(operation) -> None:
    for delay in (*_SETTINGS_RETRY_DELAYS, None):
        try:
            operation()
            return
        except OSError as exc:
            # Checking winerror rather than errno is intentional: ordinary
            # POSIX EACCES, disk-full and other I/O failures must not be retried.
            if delay is None or getattr(exc, "winerror", None) not in _WINDOWS_SHARING_ERRORS:
                raise
            time.sleep(delay)


def _discard_settings_stage(temporary: Path) -> None:
    try:
        _retry_windows_sharing(lambda: temporary.unlink(missing_ok=True))
    except OSError:
        # A scanner may still own the unique temp file. Do not mask the
        # original publication/flush error or report a committed save failed.
        # An abandoned staging file cannot replace the actual settings.
        pass


class SettingsStore:
    """Per-user preferences by default; portable storage is explicit.

    Saves are whole-file atomic replacements. Concurrent instances may be
    last-writer-wins, but never share a staging file or truncate live JSON.
    """

    def __init__(
        self, *, portable: bool = False, base_dir: Path | None = None,
        import_portable: bool = False, executable_dir: Path | None = None,
    ):
        self.path = self._resolve_path(portable=portable, base_dir=base_dir,
                                       executable_dir=executable_dir)
        self.portable=portable
        self.import_status=""
        self._invalid_existing=False
        self.import_source=(
            self._portable_path(executable_dir)
            if import_portable and not portable and base_dir is None
            else None
        )

    @staticmethod
    def _portable_path(executable_dir: Path | None = None) -> Path:
        # Nuitka's sys.argv[0] identifies the outer onefile executable;
        # __file__ instead identifies its temporary unpacked resources.
        directory = executable_dir if executable_dir is not None else Path(sys.argv[0] or sys.executable).resolve().parent
        return directory / "settings.json"

    @staticmethod
    def _resolve_path(*, portable: bool, base_dir: Path | None,
                      executable_dir: Path | None = None) -> Path:
        if base_dir is not None:
            return base_dir / "settings.json"
        if portable:
            return SettingsStore._portable_path(executable_dir)
        if sys.platform == "win32":
            fallback=Path.home() / "AppData" / "Roaming"
            root=Path(os.environ.get("APPDATA") or fallback)
        else:
            fallback=Path.home() / ".config"
            root=Path(os.environ.get("XDG_CONFIG_HOME") or fallback)
        # Environment overrides must not accidentally turn a per-user path
        # into a file in the launcher's working directory.
        if not root.is_absolute():
            root=fallback
        return root / "TwistedMirror" / "settings.json"

    @staticmethod
    def _read_settings(path: Path) -> tuple[bytes, AppSettings]:
        # A normal preference file is a few KiB; bound old/invalid input.
        with path.open("rb") as stream:
            raw=stream.read(1024*1024+1)
        if len(raw)>1024*1024:
            raise ValueError("Settings file exceeds the supported size.")
        value=json.loads(raw.decode("utf-8"))
        if not isinstance(value,dict):
            raise TypeError("settings root is not an object")
        return raw,AppSettings.from_mapping(value)

    def _stage(self, raw: bytes) -> Path:
        self.path.parent.mkdir(parents=True,exist_ok=True)
        fd,name=tempfile.mkstemp(prefix=".settings-",suffix=".tmp",dir=self.path.parent)
        temporary=Path(name)
        try:
            with os.fdopen(fd,"wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            return temporary
        except BaseException:
            _discard_settings_stage(temporary)
            raise

    def _sync_directory(self) -> None:
        # Best effort directory durability after publishing. Windows does not
        # expose portable fsync-on-directory semantics through os.open.
        if os.name=="nt":
            return
        try:
            fd=os.open(self.path.parent,os.O_RDONLY|getattr(os,"O_DIRECTORY",0))
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass

    def _import_previous_portable(self) -> AppSettings | None:
        source=self.import_source
        if source is None or not os.path.lexists(source):
            return None
        try:
            st=source.lstat()
            if (not stat.S_ISREG(st.st_mode)
                    or getattr(st,"st_file_attributes",0)&getattr(stat,"FILE_ATTRIBUTE_REPARSE_POINT",0x400)):
                raise ValueError("Previous settings are not an ordinary file.")
            raw,settings=self._read_settings(source)
        except (OSError,ValueError,TypeError,OverflowError,RecursionError):
            self.import_status="Previous portable settings could not be imported; the original file was retained."
            return None
        temporary=None
        try:
            temporary=self._stage(raw)
            # Publish only if the destination does not exist. Windows rename
            # is exclusive; POSIX hard-link creation is atomic and exclusive.
            # Do NOT use os.replace: another instance may have created per-user
            # settings between the initial existence check and migration.
            if os.name=="nt":
                os.rename(temporary,self.path)
            else:
                os.link(temporary,self.path)
            self._sync_directory()
        except FileExistsError:
            return None  # The existing per-user file has absolute priority.
        except OSError:
            if os.path.lexists(self.path):
                return None
            self.import_status=("Could not save imported portable settings to the per-user location. "
                                "Using them for this session; the original file was retained.")
            return settings
        finally:
            if temporary is not None:
                _discard_settings_stage(temporary)
        self.import_status="Imported previous portable settings. The original settings.json was retained."
        return settings

    def load(self) -> AppSettings:
        self.import_status=""
        self._invalid_existing=False
        # lexists also recognizes broken symlinks or invalid existing paths.
        # Such a destination must never be replaced by an old portable file.
        if not os.path.lexists(self.path):
            imported=self._import_previous_portable()
            if imported is not None:
                return imported
            if not os.path.lexists(self.path):
                return AppSettings()
        try:
            return self._read_settings(self.path)[1]
        except (OSError,ValueError,TypeError,OverflowError,RecursionError):
            self._invalid_existing=True
            self.import_status=("Existing settings could not be read. Defaults loaded; no portable import was attempted. "
                                "Automatic saves are suspended until you explicitly save Settings.")
            return AppSettings()

    def save(self, settings: AppSettings, *, automatic: bool = False) -> None:
        if automatic and self._invalid_existing:
            # Window resize/close, audio or metadata state must not destroy
            # unreadable settings merely because the application was opened.
            raise OSError("Unreadable settings retained; explicitly save Settings to replace them.")
        settings.validate()
        raw=json.dumps(settings.as_dict(),indent=2,sort_keys=True).encode("utf-8")
        temporary=self._stage(raw)
        try:
            with _SETTINGS_REPLACE_LOCK:
                _retry_windows_sharing(lambda: os.replace(temporary,self.path))
            self._sync_directory()
            if self._invalid_existing:
                self._invalid_existing=False
                self.import_status="Settings repaired after an explicit save."
        finally:
            _discard_settings_stage(temporary)
