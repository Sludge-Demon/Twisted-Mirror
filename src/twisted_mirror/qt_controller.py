from __future__ import annotations

import json
import os
import random
import shutil
import tempfile
import traceback
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image
from PySide6.QtCore import (
    Property,
    QObject,
    QRunnable,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
    Slot,
)

from .capsule import (
    CapsuleIndex,
    build_capsule_index,
    decode_capsule_to_path,
    manifest_summary,
    password_slot_id,
    unlock_password_slot,
)
from .constants import APP_VERSION
from .context_guard import ContextGuard
from .host_formats import HostInfo, host_suffix
from .png_chunks import sha256_file
from .errors import OperationCancelledError, TwistedMirrorError
from .help_text import reference_with_status
from .media_files import asset_type_label, format_asset_detail, target_extension
from .models import BuildOptions, CapsuleInspection, DecodedCapsuleFile
from .operations import (
    change_capsule_protection,
    embed_images,
    original_host_filename,
    remove_capsules,
    remove_selected_capsules,
    sanitize_target_filename,
    suggested_clean_output,
    suggested_embed_output,
    verify_capsule,
    write_decoded_file,
)
from .operation_context import OperationContext, ProgressUpdate
from .settings import DEFAULT_SHORTCUTS, AppSettings, SettingsStore
from .target_model import TargetListModel
from .organization import Organization, ROOT
from .pending_folders import PendingTree, lexical_path, scan_import, checked_stat, unsafe_link
from .video_thumbnail import VideoThumbnailController


def _resource_path(*parts: str) -> Path:
    return Path(__file__).resolve().parent.joinpath(*parts)


def _local_path(value: QUrl | str) -> Path:
    url = value if isinstance(value, QUrl) else QUrl(str(value))
    path = url.toLocalFile() if url.isLocalFile() else str(value)
    return Path(path).expanduser().resolve()


class TaskSignals(QObject):
    succeeded = Signal(object)
    failed = Signal(str, str)
    cancelled = Signal()
    discarded = Signal(object)
    progress = Signal(object)


class Task(QRunnable):
    def __init__(self, function: Callable[..., Any], *, use_context: bool = False):
        super().__init__()
        self.function = function
        self.use_context = use_context
        self.signals = TaskSignals()
        self.context = OperationContext(self.signals.progress.emit)

    @Slot()
    def run(self) -> None:
        result = None
        try:
            result = self.function(self.context) if self.use_context else self.function()
            self.context.check_cancelled()
            self.signals.succeeded.emit(result)
        except OperationCancelledError:
            # Cancellation can arrive after a complete decoded cache result
            # was produced but before the task's final cancellation check.
            if result is not None:
                self.signals.discarded.emit(result)
            self.signals.cancelled.emit()
        except Exception as exc:  # noqa: BLE001 - worker boundary reports all failures
            self.signals.failed.emit(str(exc), traceback.format_exc())


class AppController(QObject):
    stateChanged = Signal()
    gridViewportRequested = Signal(str, str)
    settingsChanged = Signal()
    toolbarOrderChanged = Signal()
    revealSequenceChanged = Signal()
    revealItemPresented = Signal(int, str, float, bool)
    messageRequested = Signal(str, str)
    operationCompleted = Signal(str, str)
    previewInvalidated = Signal(str)
    popoutRequested = Signal(str, str, str)
    layoutLeaveRequested = Signal(str, bool)
    layoutCloseApproved = Signal()
    metadataOpenRequested = Signal(str, int)

    def __init__(self, *, portable: bool = False, import_portable: bool = False,
                 settings_base_dir: Path | None = None):
        super().__init__()
        self._store = SettingsStore(portable=portable,base_dir=settings_base_dir,
                                    import_portable=import_portable)
        self._settings = self._store.load()
        self._context_guard = ContextGuard(self, cooldown_ms=self._settings.right_click_cooldown_ms)
        self._thread_pool = QThreadPool.globalInstance()
        self._temporary_dir = tempfile.TemporaryDirectory(prefix="twisted_mirror_", ignore_cleanup_errors=True)
        self._retired_paths: dict[Path, int] = {}
        self._retire_timer = QTimer(self)
        self._retire_timer.setInterval(500)
        self._retire_timer.timeout.connect(self._retry_retired_files)
        self._video_thumbnailer = VideoThumbnailController(
            Path(self._temporary_dir.name), self
        )
        self._video_thumbnailer.thumbnailReady.connect(
            self._video_thumbnail_ready
        )
        self._host_path: Path | None = None
        self._target_paths: list[Path] = []
        self._target_metadata: list[Any] = []
        self._target_thumbnails: list[Path | None] = []
        self._target_passwords: list[str | None] = []
        self._target_password_individual: list[bool] = []
        self._selected_target_paths: set[Path] = set()
        self._pending_tree = PendingTree()
        self._selected_pending_folders: set[str] = set()
        self._target_selection_anchor = -1
        self._target_index = 0
        self._target_focused = False
        self._capsules: list[CapsuleInspection] = []
        self._capsule_index_data: CapsuleIndex | None = None
        self._capsule_index = 0
        self._selected_capsule_ids: set[str] = set()
        self._selected_folder_ids: set[str] = set()
        self._capsule_selection_anchor = -1
        self._viewer_capsule_ids: list[str] = []
        # A Focus session owns stable IDs, not volatile sorted model rows.
        # Each visited folder retains the order it had before any reveal.
        self._focus_folder_orders: dict[str, list[str]] = {}
        self._host_grid_session = uuid.uuid4().hex
        self._pending_grid_session = uuid.uuid4().hex
        self._focus_navigation_request: dict[str, Any] | None = None
        self._unlock_request: dict[str, Any] | None = None
        self._revealed: dict[str, Path] = {}
        self._revealed_metadata: dict[str, Any] = {}
        self._thumbnails: dict[str, Path] = {}
        self._capsule_passwords: dict[str, str] = {}
        self._slot_keys: dict[str, bytes] = {}
        self._locked_capsule_ids: set[str] = set()
        self._pending_host_credentials: tuple[Path, dict[str, str]] | None = None
        self._pending_host_slot_keys: tuple[Path, dict[str, bytes]] | None = None
        self._pending_host_selection: tuple[Path, set[str]] | None = None
        self._target_model = TargetListModel()
        self._target_model.setParent(self)
        self._view_mode = "targets"
        self._organization: Organization | None = None
        self._grid_sort = "manual"
        self._layout_saving = False
        self._layout_saving_revision = -1
        self._layout_fast = False
        self._layout_save_queued = False
        self._layout_save_failed = False
        self._layout_leave_action = None
        self._layout_leave_waiting = False
        self._layout_autosave_timer = QTimer(self)
        self._layout_autosave_timer.setSingleShot(True)
        self._layout_autosave_timer.timeout.connect(self._layout_autosave_due)
        self._pending_layout: tuple[Path, Organization, dict[str, str]] | None = None
        self._host_details = "Drop or open a supported host."
        self._summary = reference_with_status("Waiting for input.")
        self._diagnostics = "No diagnostics yet."
        self._status = self._store.import_status or "Ready"
        self._busy = False
        self._progress_value = 0
        self._progress_maximum = 0
        self._progress_tone = "blue"
        self._progress_message = ""
        self._can_cancel = False
        self._current_task: Task | None = None
        self._task_generation = 0
        self._reveal_sequence = 0
        self._reveal_tokens: dict[str, int] = {}
        self._reveal_effects: dict[str, str] = {}
        self._reveal_queue: list[CapsuleInspection] = []
        self._reveal_active = False
        self._reveal_focus_mode = False
        self._reveal_total = 0
        self._reveal_done = 0
        self._reveal_locked_skipped = 0
        self._reveal_countdown_total = 0
        self._reveal_deadline_ms = 0
        self._reveal_generation = 0
        self._reveal_delay_timer = QTimer(self)
        self._reveal_delay_timer.setSingleShot(True)
        self._reveal_delay_timer.timeout.connect(self._reveal_next)
        self._reveal_countdown_timer = QTimer(self)
        self._reveal_countdown_timer.setInterval(100)
        self._reveal_countdown_timer.timeout.connect(self._tick_reveal_countdown)
        self._random = random.SystemRandom()
        self._log_entries: list[str] = []
        self._active_tasks: set[Task] = set()
        self._append_log(f"Twisted Mirror {APP_VERSION} started.")
        self._sync_target_model()

    def _append_log(self, message: str) -> None:
        timestamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
        self._log_entries.append(f"[{timestamp}] {message}")
        self._log_entries = self._log_entries[-500:]
        self.stateChanged.emit()

    def _set_busy(self, value: bool, status: str | None = None) -> None:
        self._busy = value
        if status is not None:
            self._status = status
        self.stateChanged.emit()

    def _run_task(
        self,
        label: str,
        function: Callable[..., Any],
        on_success: Callable[[Any], None],
        *,
        use_context: bool = False,
        cancellable: bool = False,
        tone: str = "blue",
        on_failure: Callable[[], None] | None = None,
        on_cancelled: Callable[[], None] | None = None,
        allow_during_reveal: bool = False,
    ) -> None:
        if self._busy or (self._reveal_active and not allow_during_reveal):
            self.messageRequested.emit(
                "Operation in progress", "Wait for the current operation to finish."
            )
            return
        self._append_log(label)
        self._task_generation += 1
        generation = self._task_generation
        self._progress_value = 0
        self._progress_maximum = 0
        self._progress_tone = tone
        self._progress_message = label
        self._can_cancel = cancellable
        self._set_busy(True, label)
        task = Task(function, use_context=use_context)
        self._current_task = task
        self._active_tasks.add(task)

        def succeeded(result: Any) -> None:
            self._active_tasks.discard(task)
            if generation != self._task_generation:
                self._discard_stale_result(result)
                return
            self._current_task = None
            self._can_cancel = False
            self._progress_tone = "green"
            self._progress_value = self._progress_maximum or 1
            self._progress_maximum = self._progress_maximum or 1
            self._set_busy(False, "Ready")
            on_success(result)

        def failed(message: str, trace: str) -> None:
            self._active_tasks.discard(task)
            if generation != self._task_generation:
                return
            self._current_task = None
            self._can_cancel = False
            self._progress_tone = "red"
            self._set_busy(False, "Operation failed")
            self._diagnostics = trace
            self._append_log(f"ERROR: {message}")
            self.messageRequested.emit("Twisted Mirror", message)
            if on_failure is not None:
                on_failure()
            self.stateChanged.emit()

        def cancelled() -> None:
            self._active_tasks.discard(task)
            if generation != self._task_generation:
                return
            self._current_task = None
            self._can_cancel = False
            self._progress_tone = "red"
            self._set_busy(False, "Operation cancelled")
            self._append_log("Operation cancelled.")
            if on_cancelled is not None:
                on_cancelled()

        def progress(update: ProgressUpdate) -> None:
            if generation != self._task_generation:
                return
            self._progress_value = update.current
            self._progress_maximum = update.total
            self._progress_tone = update.tone
            self._progress_message = update.message or label
            self._status = self._progress_message
            self.stateChanged.emit()

        task.signals.succeeded.connect(succeeded)
        task.signals.failed.connect(failed)
        task.signals.cancelled.connect(cancelled)
        task.signals.discarded.connect(self._discard_stale_result)
        task.signals.progress.connect(progress)
        self._thread_pool.start(task)

    def _discard_stale_result(self, value: Any) -> None:
        if isinstance(value, Path):
            root = Path(self._temporary_dir.name)
            if value.parent.parent == root and value.parent.name.startswith("reveal-"):
                shutil.rmtree(value.parent, ignore_errors=True)
            elif value.parent == root and value.name.endswith("-source-thumb.png"):
                self._retire_file(value)
        elif isinstance(value, dict):
            for item in value.values():
                self._discard_stale_result(item)
        elif isinstance(value, (tuple,list)):
            for item in value:
                self._discard_stale_result(item)

    def _current_capsule(self) -> CapsuleInspection | None:
        if 0 <= self._capsule_index < len(self._capsules):
            return self._capsules[self._capsule_index]
        return None

    def _capsule_name(self, capsule: CapsuleInspection) -> str:
        revealed = self._revealed_metadata.get(capsule.capsule_id)
        if revealed is not None:
            return str(revealed.name)
        target = capsule.manifest.get("target", {})
        return str(target.get("name", "Encrypted target"))

    def _capsule_detail(self, capsule: CapsuleInspection) -> str:
        revealed = self._revealed_metadata.get(capsule.capsule_id)
        if revealed is not None:
            return format_asset_detail(revealed)
        target = capsule.manifest.get("target", {})
        size = target.get("size")
        if isinstance(size, int):
            return f"{capsule.profile} · {size:,} bytes"
        return f"{capsule.profile} · password protected"

    def _capsule_kind(self, capsule: CapsuleInspection) -> str:
        revealed = self._revealed_metadata.get(capsule.capsule_id)
        if revealed is not None:
            return str(revealed.kind)
        target = capsule.manifest.get("target", {})
        if not isinstance(target, dict) or target.get("details_encrypted"):
            return "locked"
        kind = str(target.get("kind", ""))
        if kind:
            return kind
        return "image" if target.get("image_format") or target.get("width") else "file"

    def _capsule_accessible(self, capsule: CapsuleInspection) -> bool:
        if capsule.status == "corrupt" or capsule.capsule_id in self._locked_capsule_ids:
            return False
        if not capsule.encrypted:
            return True
        slot_id = password_slot_id(capsule.manifest)
        return (
            capsule.capsule_id in self._revealed
            or (slot_id is not None and slot_id in self._slot_keys)
            or (slot_id is None and capsule.capsule_id in self._capsule_passwords)
        )

    def _grid_sort_key(self, row: dict[str, Any], mode: str) -> tuple:
        folder = row["sourceKind"] == "folder"
        info = self._capsules[row["itemIndex"]].manifest.get("target", {}) if not folder else {}
        size = info.get("size") if isinstance(info, dict) else None
        name = row["name"].casefold()
        criteria = {
            "name": name, "type": row["kind"],
            "size": size if isinstance(size, int) else -1,
            "lock": 0 if row["unlocked"] else 1,
        }
        return criteria[mode], name, row["itemId"]

    def _ordered_folder_members(self, folder: str, *, capsules_by_id=None) -> tuple[list[str], list[str]]:
        """Return folder and capsule IDs in the exact Grid presentation order.

        Uses only currently available metadata (encrypted placeholders stay
        placeholders). Never decodes or unlocks in order to sort.
        """
        org = self._organization
        if not org:
            return [], [c.capsule_id for c in self._capsules]
        if capsules_by_id is None:
            capsules_by_id = {c.capsule_id: (i, c) for i, c in enumerate(self._capsules)}
        folders = []
        capsules = []
        for token in org.children.get(folder, []):
            if token in org.folders:
                folders.append({"itemId": token, "itemIndex": -1, "sourceKind": "folder",
                                "name": org.folders[token], "kind": "folder", "unlocked": True})
            elif token in capsules_by_id:
                index, capsule = capsules_by_id[token]
                capsules.append({"itemId": token, "itemIndex": index, "sourceKind": "capsule",
                                 "name": self._capsule_name(capsule), "kind": self._capsule_kind(capsule),
                                 "unlocked": self._capsule_accessible(capsule)})
        mode = org.sort_modes.get(folder, "manual")
        if mode != "manual":
            folders.sort(key=lambda r: self._grid_sort_key(r, mode))
            capsules.sort(key=lambda r: self._grid_sort_key(r, mode))
        return [r["itemId"] for r in folders], [r["itemId"] for r in capsules]

    def _capsule_folder(self, capsule_id: str) -> str:
        return self._organization.parent(capsule_id) if self._organization else ROOT

    def _clear_focus_orders(self) -> None:
        self._focus_folder_orders.clear()
        self._viewer_capsule_ids.clear()

    def _freeze_folder_order(self, folder: str, *, capsules_by_id=None) -> None:
        if folder not in self._focus_folder_orders:
            self._focus_folder_orders[folder] = self._ordered_folder_members(
                folder, capsules_by_id=capsules_by_id
            )[1]

    def _focus_navigation_ids(self) -> list[str]:
        if not self._target_focused:
            return self._visible_capsule_ids()
        known = {c.capsule_id for c in self._capsules}
        if self._viewer_capsule_ids:
            return [cid for cid in self._viewer_capsule_ids if cid in known]
        current = self._current_capsule()
        folder = self._capsule_folder(current.capsule_id) if current else (
            self._organization.current if self._organization else ROOT
        )
        order = self._focus_folder_orders.get(folder)
        if order is None:
            order = self._ordered_folder_members(folder)[1]
        # A real layout mutation/removal cannot leave an invalid navigation
        # target. A mere metadata/sort update does not otherwise reshuffle it.
        actual = set(self._organization.children.get(folder, [])) if self._organization else known
        ids = [cid for cid in order if cid in known and cid in actual]
        if current and current.capsule_id not in ids:
            # Defensive recovery after an actual membership mutation, not
            # after an ordinary metadata-driven sort change.
            ids = self._ordered_folder_members(folder)[1]
            self._focus_folder_orders[folder] = ids
        return ids

    def _ordered_capsules_for_focus(
        self, capsules: list[CapsuleInspection], *, use_frozen: bool = False,
    ) -> list[CapsuleInspection]:
        """Folder-first tree traversal with the same per-folder Grid comparator."""
        if not self._organization:
            return list(capsules)
        requested = {c.capsule_id: c for c in capsules}
        by_id = {c.capsule_id: (i, c) for i, c in enumerate(self._capsules)}
        result = []
        stack = [(ROOT, False)]
        while stack:
            folder, emit = stack.pop()
            folders, direct = self._ordered_folder_members(folder, capsules_by_id=by_id)
            if emit:
                if use_frozen and folder in self._focus_folder_orders:
                    valid = set(direct)
                    frozen = [cid for cid in self._focus_folder_orders[folder] if cid in valid]
                    frozen_set = set(frozen)
                    direct = frozen + [cid for cid in direct if cid not in frozen_set]
                result.extend(requested.pop(cid) for cid in direct if cid in requested)
            else:
                stack.append((folder, True))
                stack.extend((child, False) for child in reversed(folders))
        # Invalid or unavailable organization data must not lose requested
        # items, but normal canonical trees consume every known capsule.
        result.extend(requested.values())
        return result

    def _sync_target_model(self) -> None:
        rows: list[dict[str, Any]] = []
        if self._view_mode == "capsules":
            for index, capsule in enumerate(self._capsules):
                capsule_id = capsule.capsule_id
                thumbnail = self._thumbnails.get(capsule_id)
                kind = self._capsule_kind(capsule)
                rows.append(
                    {
                        "itemIndex": index,
                        "itemId": capsule_id,
                        "sourceKind": "capsule",
                        "name": self._capsule_name(capsule),
                        "detail": self._capsule_detail(capsule),
                        "kind": kind,
                        "typeLabel": asset_type_label(kind),
                        "thumbnail": thumbnail.as_uri() if thumbnail else "",
                        "encrypted": capsule.encrypted,
                        "unlocked": self._capsule_accessible(capsule),
                        "revealed": capsule_id in self._revealed,
                        "passwordAssigned": capsule_id in self._capsule_passwords,
                        "status": (
                            "revealed"
                            if capsule_id in self._revealed
                            else ("unlocked" if self._capsule_accessible(capsule) else capsule.status)
                        ),
                        "selected": capsule_id in self._selected_capsule_ids,
                        "partiallySelected": False,
                        "revealToken": self._reveal_tokens.get(capsule_id, 0),
                        "revealEffect": self._reveal_effects.get(capsule_id, "none"),
                    }
                )
        else:
            for index, (path, metadata) in enumerate(
                zip(self._target_paths, self._target_metadata, strict=True)
            ):
                thumbnail = (
                    self._target_thumbnails[index]
                    if index < len(self._target_thumbnails)
                    else None
                )
                password = (
                    self._target_passwords[index]
                    if index < len(self._target_passwords)
                    else None
                )
                rows.append(
                    {
                        "itemIndex": index,
                        "itemId": str(path),
                        "sourceKind": "target",
                        "name": path.name,
                        "detail": format_asset_detail(metadata),
                        "kind": metadata.kind,
                        "typeLabel": asset_type_label(metadata.kind),
                        "thumbnail": thumbnail.as_uri() if thumbnail else path.as_uri(),
                        "encrypted": bool(password),
                        "unlocked": True,
                        "revealed": True,
                        "passwordAssigned": bool(password),
                        "status": "ready",
                        "selected": path in self._selected_target_paths,
                        "partiallySelected": False,
                        "revealToken": 0,
                        "revealEffect": "none",
                    }
                )
        if self._view_mode=="targets" and self._pending_tree.folders:
            tree=self._pending_tree
            by_id={row["itemId"]:row for row in rows}
            arranged=[]
            self._selected_pending_folders.intersection_update(tree.folders)
            self._selected_pending_folders={t for t in self._selected_pending_folders
                                            if set(tree.descendants(t))<=self._selected_target_paths}
            for token in tree.children.get(tree.current,[]):
                if token in tree.folders:
                    contents=set(tree.descendants(token))
                    full=token in self._selected_pending_folders or bool(contents) and contents<=self._selected_target_paths
                    mixed=bool(contents & self._selected_target_paths) and not full
                    arranged.append({"itemIndex":-1,"itemId":token,"sourceKind":"folder",
                                     "name":tree.folders[token],"detail":f"{len(contents)} pending file(s)",
                                     "kind":"folder","typeLabel":"Folder","thumbnail":"",
                                     "encrypted":False,"unlocked":True,"revealed":True,
                                     "passwordAssigned":False,"status":"ready","selected":full,
                                     "partiallySelected":mixed,"revealToken":0,"revealEffect":"none"})
                elif token in by_id:
                    arranged.append(by_id[token])
            rows=arranged
        if self._view_mode == "capsules" and self._organization is not None:
            org = self._organization
            by_id = {row["itemId"]: row for row in rows}
            arranged = []
            self._grid_sort = org.sort_mode
            self._selected_folder_ids.intersection_update(org.folders)
            self._selected_folder_ids = {t for t in self._selected_folder_ids if set(org.descendants(t)) <= self._selected_capsule_ids}
            for token in org.children.get(org.current, []):
                if token in org.folders:
                    contents = set(org.descendants(token))
                    full = token in self._selected_folder_ids or bool(contents) and contents <= self._selected_capsule_ids
                    mixed = bool(contents & self._selected_capsule_ids) and not full
                    arranged.append({"itemIndex": -1, "itemId": token, "sourceKind": "folder",
                                     "name": org.folders[token], "detail": f"{len(org.descendants(token))} capsule(s)",
                                     "kind": "folder", "typeLabel": "Folder", "thumbnail": "",
                                     "encrypted": False, "unlocked": True, "revealed": True,
                                     "passwordAssigned": False, "status": "ready", "selected": full, "partiallySelected": mixed,
                                     "revealToken": 0, "revealEffect": "none"})
                elif token in by_id:
                    arranged.append(by_id[token])
            # Categories remain separate even in Manual mode. The canonical
            # organization tree also enforces this, and automatic sorting is a
            # presentation-only operation within each category.
            folders = [r for r in arranged if r["sourceKind"] == "folder"]
            capsules = [r for r in arranged if r["sourceKind"] == "capsule"]
            if self._grid_sort != "manual":
                folders = sorted(folders, key=lambda r: self._grid_sort_key(r, self._grid_sort))
                capsules = sorted(capsules, key=lambda r: self._grid_sort_key(r, self._grid_sort))
            rows = folders + capsules
        self._target_model.update_rows(rows)

    def _emit_target_state(self) -> None:
        if self._view_mode != "capsules" or not self._target_focused:
            self._clear_focus_orders()
        elif (current := self._current_capsule()) is not None and not self._viewer_capsule_ids:
            self._freeze_folder_order(self._capsule_folder(current.capsule_id))
        if self._view_mode == "capsules" and self._capsules:
            capsule = self._current_capsule() or self._capsules[0]
            self._summary = reference_with_status(
                f"{len(self._capsules)} embedded asset"
                f"{'s' if len(self._capsules) != 1 else ''}.\n\n"
                f"{manifest_summary(capsule)}"
            )
        elif self._target_paths and 0<=self._target_index<len(self._target_paths):
            index = self._target_index
            metadata = self._target_metadata[index]
            security = (
                f"{sum(bool(value) for value in self._target_passwords)} of "
                f"{len(self._target_passwords)} targets protected"
            )
            self._summary = reference_with_status(
                f"{len(self._target_paths)} pending target"
                f"{'s' if len(self._target_paths) != 1 else ''}.\n"
                f"Current: {self._target_paths[index].name}\n"
                f"Type: {asset_type_label(metadata.kind)}\n"
                f"Details: {format_asset_detail(metadata)}\n"
                f"Profile: {self._settings.profile if not self._capsule_index_data or self._capsule_index_data.png_info.format == 'png' else 'Native host records'}\n"
                f"Security: {security}"
            )
        elif self._view_mode=="targets" and self._pending_tree.folders:
            self._summary=reference_with_status(
                f"{len(self._target_paths)} pending targets · {len(self._pending_tree.folders)} folder(s)."
                + (" Add at least one file to embed." if not self._target_paths else " Open a folder to preview its files."))
        elif self._host_path:
            self._summary = reference_with_status(
                "No Twisted Mirror capsule detected in this host."
            )
        else:
            self._summary = reference_with_status("Waiting for a host file.")
        self._sync_target_model()
        self.stateChanged.emit()

    def _retire_file(self, path: Path) -> None:
        """Invalidate a cache entry before trying to unlink it on Windows."""
        try:
            path.unlink(missing_ok=True)
        except OSError:
            self._retired_paths[path] = 0
            if not self._retire_timer.isActive():
                self._retire_timer.start()
        else:
            self._retired_paths.pop(path, None)
            # Unique decoded cache directories are disposable.
            if path.parent.parent == Path(self._temporary_dir.name) and path.parent.name.startswith("reveal-"):
                try:
                    path.parent.rmdir()
                except OSError:
                    pass

    @Slot()
    def _retry_retired_files(self) -> None:
        for path, attempts in list(self._retired_paths.items()):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                if attempts < 19:
                    self._retired_paths[path] = attempts + 1
                    continue
                self._append_log("A session preview is still held by another process; cleanup will be attempted at exit.")
            self._retired_paths.pop(path, None)
            try:
                if path.parent.name.startswith("reveal-"):
                    path.parent.rmdir()
            except OSError:
                pass
        if not self._retired_paths:
            self._retire_timer.stop()

    def _hide_capsule(self, capsule_id: str) -> None:
        source = self._revealed.pop(capsule_id, None)
        thumb = self._thumbnails.pop(capsule_id, None)
        if source is not None:
            self.previewInvalidated.emit(source.as_uri())
            self._video_thumbnailer.cancel_source(source)
            self._retire_file(source)
        if thumb is not None:
            self._retire_file(thumb)
        self._revealed_metadata.pop(capsule_id, None)

    def _forget_capsule(self, capsule_id: str) -> None:
        self._hide_capsule(capsule_id)
        self._capsule_passwords.pop(capsule_id, None)
        self._locked_capsule_ids.add(capsule_id)

    def _forget_all_capsules(self) -> None:
        for capsule_id in set(self._revealed) | set(self._thumbnails):
            self._forget_capsule(capsule_id)
        self._revealed.clear()
        self._revealed_metadata.clear()
        self._thumbnails.clear()
        self._capsule_passwords.clear()
        self._slot_keys.clear()
        self._locked_capsule_ids.clear()

    def _clear_pending_targets(self) -> None:
        self._pending_grid_session = uuid.uuid4().hex
        for path in self._target_paths:
            self.previewInvalidated.emit(path.as_uri())
            self._video_thumbnailer.cancel_source(path)
        for thumbnail in self._target_thumbnails:
            if thumbnail is not None:
                self._retire_file(thumbnail)
        self._target_paths.clear()
        self._target_metadata.clear()
        self._target_thumbnails.clear()
        self._target_passwords.clear()
        self._target_password_individual.clear()
        self._selected_target_paths.clear()
        self._selected_pending_folders.clear()
        self._pending_tree=PendingTree()
        self._target_selection_anchor = -1
        self._target_index = 0

    def _cache_thumbnail(self, source: Path, key: str) -> Path | None:
        try:
            with Image.open(source) as image:
                image.seek(0)
                preview = image.convert("RGBA")
                preview.thumbnail((420, 300), Image.Resampling.LANCZOS)
                thumbnail = Path(self._temporary_dir.name) / f"{key}-source-thumb.png"
                preview.save(thumbnail, format="PNG")
                return thumbnail
        except (OSError, ValueError, Image.DecompressionBombError):
            return None

    def _target_display_path(self) -> Path | None:
        if self._view_mode == "capsules":
            capsule = self._current_capsule()
            if capsule:
                return self._revealed.get(capsule.capsule_id) or self._thumbnails.get(
                    capsule.capsule_id
                )
            return None
        if 0 <= self._target_index < len(self._target_paths):
            return self._target_paths[self._target_index]
        return None

    def _video_thumbnail_ready(self, key: str, url: str) -> None:
        path = _local_path(QUrl(url))
        for index, source in enumerate(self._target_paths):
            if str(source) == key:
                self._target_thumbnails[index] = path
                self._emit_target_state()
                return
        for cid, source in self._revealed.items():
            if key == source.as_uri():
                self._thumbnails[cid] = path
                self._emit_target_state()
                return
        self._retire_file(path)

    @Slot(int)
    def requestVideoThumbnail(self, index: int) -> None:
        if self._view_mode == "capsules":
            if not 0 <= index < len(self._capsules):
                return
            capsule = self._capsules[index]
            if self._capsule_kind(capsule) != "video" or capsule.capsule_id in self._thumbnails:
                return
            source = self._revealed.get(capsule.capsule_id)
            if source:
                self._video_thumbnailer.request(
                    QUrl.fromLocalFile(str(source)), source.as_uri()
                )
            return
        if not 0 <= index < len(self._target_paths):
            return
        if (
            self._target_metadata[index].kind == "video"
            and self._target_thumbnails[index] is None
        ):
            source = self._target_paths[index]
            self._video_thumbnailer.request(
                QUrl.fromLocalFile(str(source)), str(source)
            )

    def _decode_to_cache(
        self,
        host: Path,
        capsule: CapsuleInspection,
        password: str | None,
        unlocked_slot_key: bytes | None = None,
        context: OperationContext | None = None,
        *,
        capsule_index: CapsuleIndex | None = None,
    ) -> tuple[Path, Path | None, Any]:
        capsule_id = capsule.capsule_id
        cache_root = Path(tempfile.mkdtemp(prefix="reveal-", dir=self._temporary_dir.name))
        provisional = cache_root / f".decode-{uuid.uuid4().hex}.bin"
        try:
            decoded = decode_capsule_to_path(
                host,
                provisional,
                password=password,
                unlocked_slot_key=unlocked_slot_key,
                capsule_id=capsule_id,
                max_target_bytes=self._settings.max_target_bytes,
                capsule_index=capsule_index if capsule_index is not None else self._capsule_index_data,
                context=context,
            )
            restored = cache_root / (
                sanitize_target_filename(decoded.target.name)
            )
            if restored != provisional:
                provisional.replace(restored)
        except BaseException:
            shutil.rmtree(cache_root, ignore_errors=True)
            raise
        finally:
            if "restored" not in locals() or restored != provisional:
                provisional.unlink(missing_ok=True)
        thumbnail: Path | None = None
        if decoded.target.kind == "image":
            thumbnail = self._cache_thumbnail(restored, f"{capsule_id}-{uuid.uuid4().hex}")
        try:
            if context is not None:
                context.check_cancelled()
        except OperationCancelledError:
            shutil.rmtree(cache_root, ignore_errors=True)
            if thumbnail:
                thumbnail.unlink(missing_ok=True)
            raise
        return restored, thumbnail, decoded.target

    def _commit_revealed(
        self,
        cached: dict[str, tuple[Path, Path | None, Any]],
        credentials: dict[str, str],
        focus_index: int,
        slot_keys: dict[str, bytes] | None = None,
    ) -> None:
        for capsule_id, (path, thumbnail, metadata) in cached.items():
            self._revealed[capsule_id] = path
            self._revealed_metadata[capsule_id] = metadata
            if thumbnail:
                self._thumbnails[capsule_id] = thumbnail
        self._capsule_passwords.update(credentials)
        if slot_keys:
            self._slot_keys.update(slot_keys)
        self._capsule_index = focus_index
        focus_id = self._capsules[focus_index].capsule_id
        self._view_mode = "capsules"
        self._target_focused = True
        if slot_keys:
            accessible = sum(
                1 for capsule in self._capsules if self._capsule_accessible(capsule)
            )
            self._append_log(
                f"Unlocked {len(slot_keys)} password slot"
                f"{'s' if len(slot_keys) != 1 else ''}; {accessible} target"
                f"{'s are' if accessible != 1 else ' is'} accessible."
            )
        else:
            self._append_log(
                f"Revealed {len(cached)} capsule{'s' if len(cached) != 1 else ''}."
            )
        self._emit_target_state()
        self.requestVideoThumbnail(focus_index)
        self._reveal_sequence += 1
        self.revealSequenceChanged.emit()

    @Property(str, notify=stateChanged)
    def hostSource(self) -> str:
        return self._host_path.as_uri() if self._host_path else ""

    @Property(str, notify=stateChanged)
    def hostFileUrl(self) -> str:
        return self.hostSource

    @Property(str, notify=stateChanged)
    def hostKind(self) -> str:
        info = self._capsule_index_data.png_info if self._capsule_index_data else None
        if isinstance(info, HostInfo):
            return {"pdf": "pdf", "flac": "audio", "mp4": "video", "mkv": "video"}.get(info.format, "image")
        suffix = self._host_path.suffix.lower() if self._host_path else ""
        return {".pdf":"pdf", ".flac":"audio", ".mp4":"video", ".m4v":"video", ".mkv":"video"}.get(suffix,"image")

    @Property(str, notify=stateChanged)
    def hostSuffix(self) -> str:
        if self._host_path and self._capsule_index_data:
            try:
                return host_suffix(self._host_path).lstrip(".")
            except (OSError, TwistedMirrorError):
                pass
        return "png"

    @Property(bool, notify=stateChanged)
    def hostWritable(self) -> bool:
        if self._capsule_index_data is None:
            return False
        info = self._capsule_index_data.png_info
        return not isinstance(info, HostInfo) or not info.read_only_reason

    @Property(str, notify=stateChanged)
    def targetSource(self) -> str:
        path = self._target_display_path()
        return path.as_uri() if path else ""

    @Property(str, notify=stateChanged)
    def targetPreviewSource(self) -> str:
        if self._view_mode == "capsules":
            capsule = self._current_capsule()
            if capsule and self._capsule_kind(capsule) == "video":
                thumbnail = self._thumbnails.get(capsule.capsule_id)
                return thumbnail.as_uri() if thumbnail else ""
            if capsule and self._capsule_kind(capsule) == "image":
                metadata = self._revealed_metadata.get(capsule.capsule_id)
                if metadata and metadata.extension in {".avif", ".heic"}:
                    thumbnail = self._thumbnails.get(capsule.capsule_id)
                    if thumbnail:
                        return thumbnail.as_uri()
        elif 0 <= self._target_index < len(self._target_metadata):
            metadata = self._target_metadata[self._target_index]
            if metadata.kind == "video":
                thumbnail = self._target_thumbnails[self._target_index]
                return thumbnail.as_uri() if thumbnail else ""
            if metadata.extension in {".avif", ".heic"}:
                thumbnail = self._target_thumbnails[self._target_index]
                if thumbnail:
                    return thumbnail.as_uri()
        return self.targetSource

    @Property(str, notify=stateChanged)
    def targetViewerSource(self) -> str:
        return self.targetPreviewSource if self.currentTargetKind == "image" else self.targetSource

    @Property(str, notify=stateChanged)
    def hostTitle(self) -> str:
        return self._host_path.name if self._host_path else "HOST"

    @Property(str, notify=stateChanged)
    def targetTitle(self) -> str:
        if self._view_mode == "capsules":
            capsule = self._current_capsule()
            if not capsule:
                return "TARGET"
            prefix = (
                "REVEALED"
                if capsule.capsule_id in self._revealed
                else ("UNLOCKED" if self._capsule_accessible(capsule) else "CAPSULE")
            )
            return f"{prefix} · {self._capsule_name(capsule)}"
        if 0 <= self._target_index < len(self._target_paths):
            return self._target_paths[self._target_index].name
        return "TARGET"

    @Property(str, notify=stateChanged)
    def hostDetails(self) -> str:
        return self._host_details

    @Property(str, notify=stateChanged)
    def targetDetails(self) -> str:
        if self._view_mode == "capsules":
            capsule = self._current_capsule()
            if not capsule:
                return "Drop or open target files."
            state = "unlocked" if self._capsule_accessible(capsule) else capsule.status
            return f"{state} · {self._capsule_detail(capsule)}"
        if 0 <= self._target_index < len(self._target_metadata):
            metadata = self._target_metadata[self._target_index]
            return format_asset_detail(metadata)
        return "Drop or open target files."

    @Property(str, notify=stateChanged)
    def summaryText(self) -> str:
        return self._summary

    @Property(str, notify=stateChanged)
    def diagnosticsText(self) -> str:
        return self._diagnostics

    @Property(str, notify=stateChanged)
    def logText(self) -> str:
        return "\n".join(self._log_entries)

    @Property(str, notify=stateChanged)
    def statusText(self) -> str:
        return self._status

    @Property(str, notify=stateChanged)
    def manifestText(self) -> str:
        capsule = self._current_capsule()
        return (
            json.dumps(capsule.manifest, ensure_ascii=False, indent=2, sort_keys=True)
            if capsule
            else "No manifest loaded."
        )

    @Slot(result=str)
    def manifestJson(self) -> str:
        return self.manifestText

    @Property(bool, notify=stateChanged)
    def busy(self) -> bool:
        return self._busy

    @Property(bool, notify=stateChanged)
    def operationActive(self) -> bool:
        return (self._busy or self._reveal_active or self._layout_saving
                or self.focusNavigationPending or self._unlock_request is not None)

    @Property(bool, notify=stateChanged)
    def revealProcessActive(self) -> bool:
        return self._reveal_active

    @Property(str, notify=stateChanged)
    def revealProcessText(self) -> str:
        if not self._reveal_active:
            return ""
        return f"Revealing {self._reveal_done} / {self._reveal_total}"

    @Property(int, notify=stateChanged)
    def revealCountdownRemainingMs(self) -> int:
        return max(0, self._reveal_delay_timer.remainingTime())

    @Property(int, notify=stateChanged)
    def revealCountdownTotalMs(self) -> int:
        return self._reveal_countdown_total

    @Property(int, notify=stateChanged)
    def progressValue(self) -> int:
        if self._reveal_active and not self._busy:
            return self._reveal_done
        return self._progress_value

    @Property(int, notify=stateChanged)
    def progressMaximum(self) -> int:
        if self._reveal_active and not self._busy:
            return self._reveal_total
        return self._progress_maximum

    @Property(bool, notify=stateChanged)
    def progressIndeterminate(self) -> bool:
        return self._busy and self._progress_maximum <= 0

    @Property(str, notify=stateChanged)
    def progressTone(self) -> str:
        return self._progress_tone

    @Property(bool, notify=stateChanged)
    def canCancel(self) -> bool:
        return self._can_cancel or self._reveal_active

    @Property(bool, notify=stateChanged)
    def hasHost(self) -> bool:
        return self._host_path is not None

    @Property(bool, notify=stateChanged)
    def hasTarget(self) -> bool:
        return bool(self._target_paths)

    @Property(bool, notify=stateChanged)
    def hasPendingFolders(self) -> bool:
        return bool(self._pending_tree.folders)

    @Property(bool, notify=stateChanged)
    def pendingTreeReady(self) -> bool:
        return self._view_mode=="targets" and self.hasPendingFolders

    @Property(int, notify=stateChanged)
    def pendingEntryCount(self) -> int:
        return len(self._target_paths)+len(self._pending_tree.folders)

    @Property(bool, notify=stateChanged)
    def pendingFolderSelected(self) -> bool:
        return self._view_mode=="targets" and bool(self._selected_pending_folders)

    @Property(bool, notify=stateChanged)
    def hasCurrentPendingTarget(self) -> bool:
        return (self._view_mode=="targets" and 0<=self._target_index<len(self._target_paths)
                and (not self.pendingTreeReady or self._target_paths[self._target_index] in self._pending_tree.direct_files()))

    def _visible_pending_paths(self):
        return self._pending_tree.direct_files() if self.pendingTreeReady else list(self._target_paths)

    def _select_pending_current(self):
        visible=self._visible_pending_paths()
        self._target_index=self._target_paths.index(visible[0]) if visible else -1
        self._target_selection_anchor=-1

    @Property(bool, notify=stateChanged)
    def hasCapsule(self) -> bool:
        return bool(self._capsules)

    @Property(int, notify=stateChanged)
    def capsuleCount(self) -> int:
        return len(self._capsules)

    @Property(int, notify=stateChanged)
    def capsuleIndex(self) -> int:
        return self._capsule_index

    @Property(bool, notify=stateChanged)
    def capsuleEncrypted(self) -> bool:
        capsule = self._current_capsule()
        return bool(capsule and capsule.encrypted)

    @Property(str, notify=stateChanged)
    def capsuleStatus(self) -> str:
        capsule = self._current_capsule()
        if capsule and self._capsule_accessible(capsule):
            return "unlocked"
        return capsule.status if capsule else "none"

    @Property(int, notify=stateChanged)
    def targetCount(self) -> int:
        return len(self._capsules) if self._view_mode == "capsules" else len(self._target_paths)

    @Property(int, notify=stateChanged)
    def targetIndex(self) -> int:
        return self._capsule_index if self._view_mode == "capsules" else self._target_index

    @Property(str, notify=stateChanged)
    def targetPosition(self) -> str:
        if self._view_mode == "capsules":
            visible = self._focus_navigation_ids() if self._target_focused else self._visible_capsule_ids()
            current = self._current_capsule()
            if current and current.capsule_id in visible:
                return f"{visible.index(current.capsule_id)+1} / {len(visible)}"
            return ""
        if self.pendingTreeReady:
            visible=self._visible_pending_paths()
            if self.hasCurrentPendingTarget:
                return f"{visible.index(self._target_paths[self._target_index])+1} / {len(visible)}"
            return ""
        count = self.targetCount
        return f"{self.targetIndex + 1} / {count}" if count else ""

    @Property(bool, notify=stateChanged)
    def canNavigateTarget(self) -> bool:
        if self._view_mode == "capsules":
            return len(self._focus_navigation_ids() if self._target_focused else self._visible_capsule_ids()) > 1
        return len(self._visible_pending_paths())>1 if self.pendingTreeReady else self.targetCount > 1

    @Property(bool, notify=stateChanged)
    def canNavigateViewer(self) -> bool:
        return len(self._viewer_capsule_ids) > 1

    @Property(str, notify=stateChanged)
    def viewerPosition(self) -> str:
        capsule = self._current_capsule()
        if not capsule or capsule.capsule_id not in self._viewer_capsule_ids:
            return self.targetPosition
        return (
            f"{self._viewer_capsule_ids.index(capsule.capsule_id) + 1} / "
            f"{len(self._viewer_capsule_ids)}"
        )

    @Property(bool, notify=stateChanged)
    def focusNavigationPending(self) -> bool:
        return self._focus_navigation_request is not None

    @Property(bool, notify=stateChanged)
    def targetNavigationAllowed(self) -> bool:
        # An explicit arrow may interrupt a focused inter-item countdown,
        # but must never compete with a worker or a Grid reveal sequence.
        return bool(
            not self._busy and not self._layout_saving
            and not self._layout_leave_waiting and not self.focusNavigationPending
            and self._unlock_request is None
            and (
                not self._reveal_active
                or (self._reveal_focus_mode and self._reveal_delay_timer.isActive())
            )
        )

    @Property(QObject, constant=True)
    def contextGuard(self) -> QObject:
        return self._context_guard

    @Property(QObject, constant=True)
    def targetModel(self) -> QObject:
        return self._target_model

    @Property(bool, notify=stateChanged)
    def targetGridVisible(self) -> bool:
        return (self.pendingTreeReady or self.targetCount > 1 or (self._view_mode == "capsules" and self._organization is not None)) and not self._target_focused

    @Property(bool, notify=stateChanged)
    def currentTargetIsCapsule(self) -> bool:
        return self._view_mode == "capsules"

    @Property(str, notify=stateChanged)
    def currentTargetKind(self) -> str:
        if self._view_mode == "capsules":
            capsule = self._current_capsule()
            return self._capsule_kind(capsule) if capsule else ""
        if 0 <= self._target_index < len(self._target_metadata):
            return str(self._target_metadata[self._target_index].kind)
        return ""

    @Property(str, notify=stateChanged)
    def currentTargetTypeLabel(self) -> str:
        return asset_type_label(self.currentTargetKind) if self.currentTargetKind else ""

    @Property(bool, notify=stateChanged)
    def currentCapsuleUnlocked(self) -> bool:
        capsule = self._current_capsule()
        return bool(capsule and self._capsule_accessible(capsule))

    @Property(bool, notify=stateChanged)
    def currentCapsuleRevealed(self) -> bool:
        capsule = self._current_capsule()
        return bool(capsule and capsule.capsule_id in self._revealed)

    @Property(bool, notify=stateChanged)
    def currentTargetPasswordAssigned(self) -> bool:
        return bool(
            self._view_mode == "targets"
            and 0 <= self._target_index < len(self._target_passwords)
            and self._target_passwords[self._target_index]
        )

    @Property(int, notify=stateChanged)
    def revealedCapsuleCount(self) -> int:
        return sum(1 for capsule in self._capsules if capsule.capsule_id in self._revealed)

    @Property(str, notify=stateChanged)
    def currentCapsuleId(self) -> str:
        c = self._current_capsule()
        return c.capsule_id if c else ""

    @Property(int, notify=stateChanged)
    def protectedUnlockedCount(self) -> int:
        return sum(c.encrypted and self._capsule_accessible(c) for c in self._capsules)

    @Property(int, notify=stateChanged)
    def unlockedCapsuleCount(self) -> int:
        return sum(1 for capsule in self._capsules if self._capsule_accessible(capsule))

    @Property(int, notify=stateChanged)
    def lockedCapsuleCount(self) -> int:
        return sum(
            1
            for capsule in self._capsules
            if capsule.encrypted
            and capsule.status != "corrupt"
            and not self._capsule_accessible(capsule)
        )

    @Property(int, notify=stateChanged)
    def selectedCapsuleCount(self) -> int:
        available = {capsule.capsule_id for capsule in self._capsules}
        return len(self._selected_capsule_ids & available)

    @Property(bool, notify=stateChanged)
    def selectedCapsulesAllRevealed(self) -> bool:
        selected = self._ordered_selected_capsules()
        return bool(selected) and all(
            capsule.capsule_id in self._revealed for capsule in selected
        )

    @Property(bool, notify=stateChanged)
    def selectedCapsulesAnyRevealed(self) -> bool:
        return any(
            capsule.capsule_id in self._revealed
            for capsule in self._ordered_selected_capsules()
        )

    @Property(int, notify=stateChanged)
    def unrevealedUnlockedCapsuleCount(self) -> int:
        return sum(
            1
            for capsule in self._capsules
            if self._capsule_accessible(capsule)
            and capsule.capsule_id not in self._revealed
        )

    @Property(int, notify=stateChanged)
    def selectedPendingTargetCount(self) -> int:
        available = set(self._target_paths)
        return len(self._selected_target_paths & available)

    def _action_capsules(self) -> list[CapsuleInspection]:
        selected = self._ordered_selected_capsules()
        current = self._current_capsule()
        return selected or ([current] if current and not self._selected_folder_ids else [])

    @staticmethod
    def _group_key(capsule: CapsuleInspection) -> str:
        slot = password_slot_id(capsule.manifest)
        return "slot:" + slot if slot else capsule.capsule_id

    @Property(str, notify=stateChanged)
    def selectionPasswordMode(self) -> str:
        selected = self._action_capsules()
        protected = [c for c in selected if c.encrypted and c.status != "corrupt"]
        if not protected:
            return "none"
        locked = [c for c in protected if not self._capsule_accessible(c)]
        if not locked:
            return "unlocked"
        if len(locked) != len(selected):
            return "mixed"
        if len({self._group_key(c) for c in locked}) > 1:
            return "multiple"
        return "password"

    @Property(str, notify=stateChanged)
    def passwordSelectionSignature(self) -> str:
        return self.selectionPasswordMode + ":" + "|".join(sorted({self._group_key(c) for c in self._action_capsules() if c.encrypted}))

    @Property(int, notify=stateChanged)
    def actionLockedCount(self) -> int:
        return sum(c.encrypted and c.status != "corrupt" and not self._capsule_accessible(c) for c in self._action_capsules())

    @Property(int, notify=stateChanged)
    def actionUnlockedCount(self) -> int:
        return sum(c.encrypted and self._capsule_accessible(c) for c in self._action_capsules())

    @Property(int, notify=stateChanged)
    def lockRippleCount(self) -> int:
        selected = {c.capsule_id for c in self._action_capsules()}
        groups = {self._group_key(c) for c in self._action_capsules() if c.encrypted and self._capsule_accessible(c)}
        return sum(c.capsule_id not in selected and c.encrypted and self._capsule_accessible(c)
                   and self._group_key(c) in groups for c in self._capsules)

    @Slot(str)
    @Slot(str, bool)
    def unlockSelection(self, password: str, allow_auto_reveal: bool = True) -> None:
        if self.selectionPasswordMode != "password":
            return
        selected = self._action_capsules()
        preferred = next(c for c in selected if c.encrypted and not self._capsule_accessible(c))
        self._unlock_with_password(self._capsules.index(preferred), password, action_name="Unlock Selection",
                                   allow_auto_reveal=allow_auto_reveal)

    @Slot("QVariantList", result=bool)
    def capsuleIdsAccessible(self, ids: list[str]) -> bool:
        wanted = set(ids)
        found = [c for c in self._capsules if c.capsule_id in wanted]
        return bool(wanted) and len(found) == len(wanted) and all(self._capsule_accessible(c) for c in found)

    @Property(int, notify=stateChanged)
    def selectedLockedCapsuleCount(self) -> int:
        return sum(
            1
            for capsule in self._capsules
            if capsule.capsule_id in self._selected_capsule_ids
            and capsule.encrypted
            and capsule.status != "corrupt"
            and not self._capsule_accessible(capsule)
        )

    @Property("QVariantList", notify=stateChanged)
    def selectedCapsuleIds(self) -> list[str]:
        return [
            capsule.capsule_id
            for capsule in self._capsules
            if capsule.capsule_id in self._selected_capsule_ids
        ]

    @Property("QVariantList", notify=stateChanged)
    def lockedCapsuleChoices(self) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        seen_slots: set[str] = set()
        for index, capsule in enumerate(self._capsules):
            if (
                not capsule.encrypted
                or capsule.status == "corrupt"
                or self._capsule_accessible(capsule)
            ):
                continue
            slot_id = password_slot_id(capsule.manifest)
            if slot_id:
                if slot_id in seen_slots:
                    continue
                seen_slots.add(slot_id)
                indices = [
                    item
                    for item, candidate in enumerate(self._capsules)
                    if password_slot_id(candidate.manifest) == slot_id
                ]
                count = len(indices)
                rows.append(
                    {
                        "index": indices[0],
                        "capsule_id": f"slot:{slot_id}",
                        "members": [self._capsules[i].capsule_id for i in indices],
                        "name": self._capsule_name(capsule),
                        "detail": (
                            f"Password slot · {count} target"
                            f"{'s' if count != 1 else ''}"
                        ),
                    }
                )
                continue
            rows.append(
                {
                    "index": index,
                    "capsule_id": capsule.capsule_id,
                    "members": [capsule.capsule_id],
                    "name": self._capsule_name(capsule),
                    "detail": self._capsule_detail(capsule),
                }
            )
        return rows

    @Property("QVariantList", notify=stateChanged)
    def passwordClusters(self) -> list[dict[str, Any]]:
        groups = {}
        for index, c in enumerate(self._capsules):
            if c.encrypted and c.status != "corrupt":
                key = self._group_key(c)
                row = groups.setdefault(key, {"capsule_id": key, "index": index,
                                              "members": [], "locked": False})
                row["members"].append(c.capsule_id)
                row["locked"] |= not self._capsule_accessible(c)
        for number, row in enumerate(groups.values(), 1):
            row["name"] = f"Cluster {number}"
            row["detail"] = f'{len(row["members"])} capsule(s) · ' + ("Locked" if row["locked"] else "Unlocked")
        return list(groups.values())

    @Slot(str)
    @Slot(str, bool)
    def unlockMatching(self, password: str, allow_auto_reveal: bool = True) -> None:
        if password and not self.operationActive:
            self.revealPasswordBatch({"all": password}, allow_auto_reveal)

    @Slot(str, str)
    @Slot(str, str, bool)
    def unlockCluster(self, group: str, password: str, allow_auto_reveal: bool = True) -> None:
        if password and not self.operationActive and any(r["capsule_id"] == group and r["locked"] for r in self.passwordClusters):
            self.revealPasswordBatch({group: password}, allow_auto_reveal)

    @Property("QVariantMap", notify=settingsChanged)
    def settings(self) -> dict[str, Any]:
        return self._settings.as_dict()

    @Property("QVariantList", notify=toolbarOrderChanged)
    def toolbarOrder(self) -> list[str]:
        return list(self._settings.toolbar_order)

    @Property(str, constant=True)
    def settingsPath(self) -> str:
        # Shown in Settings, not persisted in the operation log.
        return str(self._store.path)

    @Property(str, notify=settingsChanged)
    def settingsImportStatus(self) -> str:
        return self._store.import_status

    @Property("QVariantMap", constant=True)
    def defaultSettings(self) -> dict[str, Any]:
        return AppSettings().as_dict()

    @Slot(str, result=str)
    def shortcut(self, action: str) -> str:
        return self._settings.shortcut_bindings.get(
            action, DEFAULT_SHORTCUTS.get(action, "")
        )

    @Property(str, notify=settingsChanged)
    def embeddedOutputFolderUrl(self) -> str:
        value = self._settings.embedded_output_folder
        return Path(value).as_uri() if value else ""

    @Property(bool, notify=settingsChanged)
    def hasEmbeddedOutputFolder(self) -> bool:
        value = self._settings.embedded_output_folder
        return bool(value and Path(value).is_dir())

    @Property(str, notify=settingsChanged)
    def extractedOutputFolderUrl(self) -> str:
        value = self._settings.extracted_output_folder
        return Path(value).as_uri() if value else ""

    @Property(bool, notify=settingsChanged)
    def hasExtractedOutputFolder(self) -> bool:
        value = self._settings.extracted_output_folder
        return bool(value and Path(value).is_dir())

    @Property(int, notify=revealSequenceChanged)
    def revealSequence(self) -> int:
        return self._reveal_sequence

    @Property(str, constant=True)
    def appIconUrl(self) -> str:
        return _resource_path("assets", "twisted-mirror.svg").as_uri()

    @Property(str, constant=True)
    def crackSoundUrl(self) -> str:
        return _resource_path("assets", "glass-crack.mp3").as_uri()

    @Property(str, constant=True)
    def whooshSoundUrl(self) -> str:
        return _resource_path("assets", "whoosh.mp3").as_uri()

    @Slot(QUrl, result=str)
    def localPath(self, url: QUrl) -> str:
        return str(_local_path(url))

    @Slot(str)
    def reloadAfterMetadataSave(self, path: str) -> None:
        output = Path(path).resolve()
        if self._organization:
            self._pending_layout = (output, self._organization, {})
        self._load_host(QUrl.fromLocalFile(str(output)))

    @Slot(QUrl)
    def loadHost(self, url: QUrl) -> None:
        if self._layout_saving:
            self.messageRequested.emit("TARGET layout","Finish saving the current layout before opening another HOST.")
            return
        if self.layoutDirty:
            self._request_layout_leave("open another HOST", lambda:self._load_host(url))
            return
        self._load_host(url)

    def _load_host(self, url: QUrl) -> None:
        if self.operationActive:
            self.messageRequested.emit("Operation in progress", "Stop or finish the current operation before opening another host.")
            return
        self._layout_autosave_timer.stop()
        self._layout_fast=False
        self._layout_save_failed=False
        self._layout_save_queued=False
        path = _local_path(url)
        seed_credentials: dict[str, str] = {}
        seed_slot_keys: dict[str, bytes] = {}
        seed_selection: set[str] = set()
        if (
            self._pending_host_credentials is not None
            and self._pending_host_credentials[0] == path
        ):
            seed_credentials = dict(self._pending_host_credentials[1])
        if (
            self._pending_host_slot_keys is not None
            and self._pending_host_slot_keys[0] == path
        ):
            seed_slot_keys = dict(self._pending_host_slot_keys[1])
        if (
            self._pending_host_selection is not None
            and self._pending_host_selection[0] == path
        ):
            seed_selection = set(self._pending_host_selection[1])
        if self._host_path is not None:
            self.previewInvalidated.emit(self._host_path.as_uri())
        self._forget_all_capsules()
        self._clear_focus_orders()
        self._host_grid_session = uuid.uuid4().hex
        self._selected_capsule_ids.clear()
        self._selected_folder_ids.clear()
        self._capsules = []
        self._organization = None
        self._capsule_index_data = None
        # Keep the chosen host visible while the structural scan runs. Clearing
        # HOST cancels this job and invalidates its callback.
        self._host_path = path
        self._host_details = "Inspecting host structure…"
        self._emit_target_state()

        settings_snapshot = AppSettings.from_mapping(self._settings.as_dict())

        def inspect(context: OperationContext) -> dict[str, Any]:
            index_data = build_capsule_index(
                path,
                max_payload_bytes=settings_snapshot.max_target_bytes,
                verify_payload=False,
                context=context,
            )
            accepted_credentials: dict[str, str] = {}
            accepted_slot_keys = dict(seed_slot_keys)
            capsules = list(index_data.inspections)
            # Restore session credentials after an atomic rewrite without
            # decoding every target. Each unique v3 slot costs one Argon2 run.
            seen_slots: set[str] = set(accepted_slot_keys)
            for position, capsule in enumerate(capsules, start=1):
                context.report(
                    "unlock",
                    position,
                    len(capsules),
                    "Restoring cached capsule keys",
                    "yellow",
                )
                password = seed_credentials.get(capsule.capsule_id)
                if not password or capsule.status == "corrupt":
                    continue
                slot_id = password_slot_id(capsule.manifest)
                try:
                    if slot_id and slot_id not in seen_slots:
                        accepted_slot_keys[slot_id] = unlock_password_slot(
                            capsule.manifest, password
                        )
                        seen_slots.add(slot_id)
                    elif not slot_id:
                        # Legacy capsules require their password later when
                        # first revealed; retain it only for this host session.
                        accepted_credentials[capsule.capsule_id] = password
                except TwistedMirrorError:
                    continue
            return {
                "index": index_data,
                "capsules": capsules,
                "credentials": accepted_credentials,
                "slot_keys": accepted_slot_keys,
            }

        def loaded(result: dict[str, Any]) -> None:
            index_data = result["index"]
            png = index_data.png_info
            self._pending_host_credentials = None
            self._pending_host_slot_keys = None
            self._pending_host_selection = None
            self._host_path = path
            self._host_stat = path.stat()
            self._capsules = result["capsules"]
            self._capsule_index_data = index_data
            available_ids = {capsule.capsule_id for capsule in self._capsules}
            ordered_ids = [capsule.capsule_id for capsule in self._capsules]
            pending_layout, self._pending_layout = self._pending_layout, None
            if pending_layout and pending_layout[0] == path and ordered_ids:
                try:
                    updated = pending_layout[1].copy_to_new_host(path, ordered_ids, pending_layout[2])
                    if updated is not None:
                        index_data=updated
                        png=index_data.png_info
                        self._apply_layout_index(updated)
                except (OSError, TwistedMirrorError) as exc:
                    self._append_log(f"HOST saved; embedded layout could not be carried forward: {exc}")
                    self.messageRequested.emit("TARGET layout", str(exc))
            self._organization = Organization(path, ordered_ids, info=png,
                                               max_payload_bytes=self._settings.max_target_bytes,deferred=True)
            self._refresh_fast_layout_capability(png)
            restore_folder = getattr(self, "_pending_folder_restore", ROOT)
            self._pending_folder_restore = ROOT
            if restore_folder in self._organization.children:
                self._organization.current = restore_folder
            self._grid_sort = self._organization.sort_mode
            if getattr(self,"_pending_clipboard_restore",None):
                self._organization.clipboard = self._pending_clipboard_restore
                self._pending_clipboard_restore = None
            if self._organization.error:
                self._append_log(self._organization.error)
                self.messageRequested.emit("TARGET layout", self._organization.error)
            self._selected_capsule_ids = seed_selection & available_ids
            if not self._selected_capsule_ids and self._capsules:
                self._selected_capsule_ids = {self._capsules[0].capsule_id}
            self._capsule_index = next(
                (
                    index
                    for index, capsule in enumerate(self._capsules)
                    if capsule.capsule_id in self._selected_capsule_ids
                ),
                0,
            )
            self._target_focused = len(self._capsules) <= 1 and not (self._organization and self._organization.folders)
            self._revealed = {}
            self._thumbnails = {}
            self._revealed_metadata = {}
            self._capsule_passwords = dict(result["credentials"])
            self._slot_keys = dict(result["slot_keys"])
            size_text = f"{png.width} × {png.height} · " if png.width else ""
            self._host_details = (
                f"{png.label} · {size_text}{png.size:,} bytes · "
                f"{len(png.records)} records" + (" · Animated" if png.animated else "")
                + (" · Read-only" if png.read_only_reason else "")
            )
            if self._capsules:
                self._view_mode = "capsules"
                self._summary = reference_with_status(
                    f"{len(self._capsules)} embedded asset"
                    f"{'s' if len(self._capsules) != 1 else ''}.\n\n"
                    f"{manifest_summary(self._capsules[0])}"
                )
                diagnostics: list[str] = []
                for index, capsule in enumerate(self._capsules, start=1):
                    diagnostics.extend(
                        f"Capsule {index}: {item}" for item in capsule.errors
                    )
                    if capsule.missing_parts:
                        diagnostics.append(
                            f"Capsule {index} missing parts: {capsule.missing_parts}"
                        )
                    if capsule.duplicate_parts:
                        diagnostics.append(
                            f"Capsule {index} duplicate parts: {capsule.duplicate_parts}"
                        )
                self._diagnostics = "\n".join(diagnostics) or (
                    "Host and capsule structure passed the quick inspection. "
                    "Use Verify for a full payload and restored-file SHA-256 check."
                )
                self._append_log(
                    f"Loaded {path.name}; detected {len(self._capsules)} capsule(s)."
                )
            else:
                self._view_mode = "targets"
                self._summary = reference_with_status(
                    "No Twisted Mirror capsule detected in this host."
                )
                self._diagnostics = "Host structure passed."
                self._append_log(f"Loaded clean host {path.name}.")
            if self._target_paths or self._pending_tree.folders:
                self._view_mode="targets"
                self._target_focused=len(self._target_paths)<=1 and not self._pending_tree.folders
                if self._pending_tree.folders:
                    self._select_pending_current()
            if png.read_only_reason:
                self._diagnostics += "\n" + png.read_only_reason
            self._emit_target_state()
            self.requestVideoThumbnail(self.targetIndex)
            if self._settings.auto_reveal_unencrypted and self._view_mode=="capsules":
                unencrypted = [
                    capsule
                    for capsule in self._capsules
                    if not capsule.encrypted and capsule.status != "corrupt"
                ]
                if unencrypted:
                    QTimer.singleShot(
                        0,
                        lambda: self._reveal_capsules(unencrypted, focus=False),
                    )

        self._run_task(
            f"Inspecting host {path.name}…",
            inspect,
            loaded,
            use_context=True,
            cancellable=True,
            tone="blue",
        )

    @Slot("QVariantList")
    def loadTargets(self, urls: list[Any]) -> None:
        self._load_targets(urls,allow_generic=False)

    @Slot("QVariantList")
    def loadGenericTargets(self, urls: list[Any]) -> None:
        self._load_targets(urls,allow_generic=True)

    @Slot(QUrl)
    def loadTargetFolder(self,url: QUrl) -> None:
        self._load_targets([url],allow_generic=False)

    @Slot(QUrl)
    def loadGenericTargetFolder(self,url: QUrl) -> None:
        self._load_targets([url],allow_generic=True)

    def _load_targets(self, urls: list[Any], *, allow_generic: bool) -> None:
        paths=[]
        for value in urls:
            if not isinstance(value,QUrl) and Path(str(value)).is_absolute():
                paths.append(lexical_path(str(value)))
                continue
            url=value if isinstance(value,QUrl) else QUrl(str(value))
            if url.isLocalFile():
                paths.append(lexical_path(url.toLocalFile()))
            elif not url.scheme():
                paths.append(lexical_path(str(value)))
            else:
                self.messageRequested.emit("Open TARGET","Only local file or folder paths are supported.")
        if not paths:
            return
        tree=self._pending_tree.clone()
        host=self._host_path
        max_bytes=self._settings.max_target_bytes
        selected_before=set(self._selected_target_paths)
        folders_before=set(self._selected_pending_folders)
        def inspect(context):
            batch=scan_import(tree,paths,host,max_bytes,allow_generic=allow_generic,context=context)
            thumbnails=[]
            try:
                for path,metadata in batch.files:
                    context.check_cancelled()
                    # Unique cache key even for identical file bytes in different folders.
                    batch.tree.stamps[path].verify(path)
                    thumb=self._cache_thumbnail(path,uuid.uuid4().hex) if metadata.kind=="image" else None
                    thumbnails.append(thumb)
                    batch.tree.stamps[path].verify(path)
                context.check_cancelled()
                return {"batch":batch,"thumbnails":thumbnails}
            except BaseException:
                for thumbnail in thumbnails:
                    if thumbnail is not None:
                        thumbnail.unlink(missing_ok=True)
                raise
        def loaded(result):
            batch=result["batch"]
            first_new=len(self._target_paths)
            if not self._target_paths and not self._pending_tree.folders:
                self._pending_grid_session = uuid.uuid4().hex
            self._pending_tree=batch.tree
            self._target_paths.extend(path for path,_ in batch.files)
            self._target_metadata.extend(metadata for _,metadata in batch.files)
            self._target_thumbnails.extend(result["thumbnails"])
            self._target_passwords.extend([None]*len(batch.files))
            self._target_password_individual.extend([False]*len(batch.files))
            if batch.imported_folders:
                self._pending_tree.current=ROOT
                self._selected_pending_folders=set(batch.imported_folders)|folders_before
                self._selected_target_paths=selected_before | {p for token in batch.imported_folders for p in batch.tree.descendants(token)}
                self._target_focused=False
                self._view_mode="targets"
                self._select_pending_current()
            elif batch.files:
                self._pending_tree.current=ROOT
                self._target_index=first_new
                self._selected_pending_folders.clear()
                self._selected_target_paths={self._target_paths[first_new]}
                self._target_focused=len(self._target_paths)<=1 and not self._pending_tree.folders
                self._view_mode="targets"
            self._append_log(f"Added {len(batch.files)} target file(s); {len(batch.imported_folders)} folder root(s); skipped {batch.skipped}; renamed {batch.renamed}; relocated {batch.relocated}.")
            if batch.notes:
                self._append_log("\n".join(batch.notes))
                self.messageRequested.emit("TARGET import",f"Added {len(batch.files)} file(s). Skipped {batch.skipped}; renamed {batch.renamed}; relocated {batch.relocated}.\n"+"\n".join(batch.notes))
            if batch.imported_folders and not self._target_paths:
                self.messageRequested.emit("TARGET import","Folders are staged. Add at least one supported file before embedding.")
            self._emit_target_state()
            self.requestVideoThumbnail(self._target_index)
        self._run_task("Inspecting target files and folders…",inspect,loaded,use_context=True,cancellable=True)

    @Slot(QUrl)
    def loadTarget(self, url: QUrl) -> None:
        self.loadTargets([url])

    @Slot()
    def clearHost(self) -> None:
        if self._layout_saving:
            self.messageRequested.emit("TARGET layout","Finish saving the current layout before clearing HOST.")
            return
        if self.layoutDirty:
            self._request_layout_leave("clear HOST",self._clear_host)
            return
        self._clear_host()

    def _clear_host(self) -> None:
        if self._busy and not self._can_cancel:
            self.messageRequested.emit("Operation in progress", "Wait for the current operation before clearing HOST.")
            return
        self._cancel_focus_navigation()
        self._cancel_unlock_request()
        self.interruptRevealProcess()
        if self._host_path is not None:
            self.previewInvalidated.emit(self._host_path.as_uri())
        if self._current_task is not None and self._can_cancel:
            self._current_task.context.cancel()
            self._task_generation += 1
            self._current_task = None
            self._can_cancel = False
            self._busy = False
            self._status = "Inspection stopped"
        self._layout_autosave_timer.stop()
        self._layout_fast=False
        self._layout_save_failed=False
        self._layout_save_queued=False
        self._host_path = None
        self._host_grid_session = uuid.uuid4().hex
        self._clear_focus_orders()
        self._organization = None
        self._pending_layout = None
        self._capsules = []
        self._capsule_index_data = None
        self._capsule_index = 0
        self._selected_capsule_ids.clear()
        self._selected_folder_ids.clear()
        self._capsule_selection_anchor = -1
        self._viewer_capsule_ids.clear()
        self._forget_all_capsules()
        self._clear_pending_targets()
        self._pending_host_credentials = None
        self._pending_host_slot_keys = None
        self._pending_host_selection = None
        self._view_mode = "targets"
        self._target_focused = False
        self._host_details = "Drop or open a supported host."
        self._summary = reference_with_status("Waiting for a host file.")
        self._diagnostics = "No diagnostics yet."
        self._emit_target_state()

    @Slot()
    def clearTarget(self) -> None:
        if self.operationActive:
            return
        if self._view_mode == "capsules":
            capsule = self._current_capsule()
            if capsule:
                self._hide_capsule(capsule.capsule_id)
            self._target_focused = len(self._capsules) <= 1 and not (self._organization and self._organization.folders)
            self._emit_target_state()
            return
        if not self.hasCurrentPendingTarget:
            return
        self._remove_pending({self._target_paths[self._target_index]},set())

    def _remove_pending(self, paths, folder_tokens):
        if self.operationActive or self._view_mode!="targets":
            return
        tree=self._pending_tree
        old_index=self._target_index
        old_current=self._target_paths[old_index] if 0<=old_index<len(self._target_paths) else None
        paths=set(paths)
        for token in folder_tokens:
            paths.update(tree.descendants(token))
        tree.remove_files(paths)
        removed_folders=tree.remove_folders(folder_tokens)
        for index in reversed(range(len(self._target_paths))):
            if self._target_paths[index] not in paths:
                continue
            path=self._target_paths.pop(index)
            self._target_metadata.pop(index)
            thumbnail=self._target_thumbnails.pop(index)
            if thumbnail is not None:
                self._retire_file(thumbnail)
            self.previewInvalidated.emit(path.as_uri())
            self._video_thumbnailer.cancel_source(path)
            self._target_passwords.pop(index)
            self._target_password_individual.pop(index)
        self._selected_target_paths.difference_update(paths)
        self._selected_pending_folders.difference_update(removed_folders)
        self._select_pending_current()
        if old_current in self._visible_pending_paths():
            self._target_index=self._target_paths.index(old_current)
        elif not tree.folders and self._target_paths:
            self._target_index=min(max(0,old_index),len(self._target_paths)-1)
        if self.hasCurrentPendingTarget and not self._selected_target_paths:
            self._selected_target_paths={self._target_paths[self._target_index]}
        self._target_focused=len(self._target_paths)<=1 and not self._pending_tree.folders
        if not self._target_paths and not self._pending_tree.folders and self._capsules:
            self._view_mode="capsules"
            self._capsule_index=min(self._capsule_index,max(0,len(self._capsules)-1))
            self._target_focused=len(self._capsules)<=1 and not (self._organization and self._organization.folders)
        self._emit_target_state()

    @Slot(str)
    def removePendingFolder(self,token):
        if token in self._pending_tree.folders:
            self._remove_pending(set(),{token})

    @Slot()
    def removePendingSelection(self):
        if self._selected_target_paths or self._selected_pending_folders:
            self._remove_pending(set(self._selected_target_paths),set(self._selected_pending_folders))
        else:
            self.clearTarget()

    @Slot()
    def clearAllTargets(self) -> None:
        if self.operationActive:
            return
        if self._view_mode == "capsules":
            for capsule_id in list(self._revealed):
                self._hide_capsule(capsule_id)
            self._target_focused = len(self._capsules) <= 1 and not (self._organization and self._organization.folders)
            self._emit_target_state()
            return
        self._clear_pending_targets()
        if self._capsules:
            self._view_mode = "capsules"
            self._target_focused = len(self._capsules) <= 1 and not (self._organization and self._organization.folders)
        else:
            self._target_focused = False
        self._emit_target_state()

    def _begin_target_navigation(self) -> bool:
        if not self.targetNavigationAllowed:
            return False
        if self._reveal_active:
            # At this point only a focused inter-item delay is allowed. Stop
            # its timer so autoplay cannot later undo the user's manual choice.
            self.interruptRevealProcess()
        return True

    def _focus_navigation_current(self, request: dict[str, Any]) -> bool:
        current = self._current_capsule()
        return bool(
            self._focus_navigation_request is request
            and self._target_focused and self._view_mode == "capsules"
            and self._host_path == request["host"]
            and self._capsule_index_data is request["host_index"]
            and current is not None and current.capsule_id == request["capsule_id"]
            and self._capsule_accessible(current)
        )

    def _cancel_focus_navigation(self) -> bool:
        request = self._focus_navigation_request
        if request is None:
            return False
        self._focus_navigation_request = None
        task = request.get("task")
        if task is not None and task is self._current_task:
            task.context.cancel()
        return True

    @Slot()
    def cancelViewerNavigationReveal(self) -> None:
        request = self._focus_navigation_request
        if request is not None and request["from_viewer"]:
            self._cancel_focus_navigation()
            self.stateChanged.emit()

    def _reveal_navigated_capsule(self, capsule: CapsuleInspection, *, from_viewer: bool) -> None:
        # No password prompt or unlock attempt: only use credentials that
        # are already valid in this session. Keep the pending state visible
        # before any stateChanged signal can reach the legacy image viewer.
        host = self._host_path
        if host is None or not self._capsule_accessible(capsule):
            self._emit_target_state()
            return
        cid = capsule.capsule_id
        request = {
            "host": host,
            "host_index": self._capsule_index_data,
            "capsule_id": cid,
            "from_viewer": from_viewer,
            "task": None,
        }
        self._focus_navigation_request = request
        slot_id = password_slot_id(capsule.manifest)
        slot_key = self._slot_keys.get(slot_id) if slot_id else None
        password = self._capsule_passwords.get(cid)

        def finish() -> None:
            if self._focus_navigation_request is request:
                self._focus_navigation_request = None
                self._emit_target_state()

        def perform(context: OperationContext) -> tuple[Path, Path | None, Any]:
            context.check_cancelled()
            return self._decode_to_cache(
                host, capsule, password, slot_key, context,
                capsule_index=request["host_index"],
            )

        def completed(item: tuple[Path, Path | None, Any]) -> None:
            if not self._focus_navigation_current(request) or cid in self._revealed:
                self._discard_stale_result(item)
                finish()
                return
            # The user selected this ID before decoding. Never move the
            # current index, restore Focus, or alter selection in a callback.
            self._focus_navigation_request = None
            effect = self._cache_revealed_card(cid, item)
            self._present_revealed_card(self._capsule_index, effect, focus=True)

        self._emit_target_state()
        if (
            not self._focus_navigation_current(request)
            or self._busy or self._reveal_active or self._layout_saving
            or self._layout_leave_waiting
        ):
            finish()
            return
        generation = self._task_generation
        self._run_task(
            f"Decoding {self._capsule_name(capsule)}…",
            perform, completed, use_context=True, cancellable=True,
            on_failure=finish, on_cancelled=finish,
        )
        if self._task_generation != generation + 1 or self._current_task is None:
            finish()
            return
        request["task"] = self._current_task
        # A QML observer can cancel while _run_task is dispatching its busy
        # signal, before it creates the worker. Cancel that worker as soon
        # as it exists, and let its normal completion clear busy.
        if self._focus_navigation_request is not request:
            task = request.get("task")
            if task is not None and task is self._current_task:
                task.context.cancel()

    def _navigate_to_capsule(
        self, target_id: str, *, preserve_selection: bool,
        auto_reveal: bool, from_viewer: bool,
    ) -> None:
        index = next(
            (i for i, item in enumerate(self._capsules) if item.capsule_id == target_id), -1
        )
        if index < 0:
            return
        capsule = self._capsules[index]
        if not self._target_focused:
            self._clear_focus_orders()
        if not self._viewer_capsule_ids:
            self._freeze_folder_order(self._capsule_folder(target_id))
        self._capsule_index = index
        if not preserve_selection and len(self._selected_capsule_ids) <= 1:
            self._selected_capsule_ids = {target_id}
            self._selected_folder_ids.clear()
        self._target_focused = True
        if (
            auto_reveal and target_id not in self._revealed
            and self._capsule_accessible(capsule)
        ):
            self._reveal_navigated_capsule(capsule, from_viewer=from_viewer)
            return
        self._emit_target_state()
        self.requestVideoThumbnail(index)

    def _navigate_target(
        self, step: int = 0, endpoint: int | None = None, *, from_viewer: bool = False,
    ) -> None:
        if not self._begin_target_navigation():
            return
        if self._view_mode == "capsules":
            visible = self._focus_navigation_ids() if self._target_focused else self._visible_capsule_ids()
            if not visible:
                return
            current = self._current_capsule()
            position = visible.index(current.capsule_id) if current and current.capsule_id in visible else (-1 if step > 0 else 0)
            target_id = visible[endpoint if endpoint is not None else (position + step) % len(visible)]
            # Grid-origin navigation has always entered Focus without
            # revealing hidden files. Auto reveal is for browsing from
            # an already focused target (including the legacy viewer).
            self._navigate_to_capsule(
                target_id, preserve_selection=False,
                auto_reveal=self._target_focused or from_viewer,
                from_viewer=from_viewer,
            )
            return
        visible=self._visible_pending_paths()
        if not visible:
            return
        current=self._target_paths[self._target_index] if 0<=self._target_index<len(self._target_paths) else None
        position=visible.index(current) if current in visible else (-1 if step>0 else 0)
        target=visible[endpoint if endpoint is not None else (position+step)%len(visible)]
        self._target_index=self._target_paths.index(target)
        if len(self._selected_target_paths)<=1:
            self._selected_target_paths={target}
            self._selected_pending_folders.clear()
        self._target_focused = True
        self._emit_target_state()
        self.requestVideoThumbnail(self.targetIndex)

    @Slot()
    def previousTarget(self) -> None:
        self._navigate_target(-1)

    @Slot()
    def nextTarget(self) -> None:
        self._navigate_target(1)

    @Slot()
    def firstTarget(self) -> None:
        self._navigate_target(endpoint=0)

    @Slot()
    def lastTarget(self) -> None:
        self._navigate_target(endpoint=-1)

    @Slot(int)
    def focusTarget(self, index: int) -> None:
        count = self.targetCount
        if not 0 <= index < count:
            return
        self._cancel_focus_navigation()
        self._clear_focus_orders()
        if self._view_mode == "capsules":
            self._capsule_index = index
            self._freeze_folder_order(self._capsule_folder(self._capsules[index].capsule_id))
            capsule_id = self._capsules[index].capsule_id
            if capsule_id not in self._selected_capsule_ids:
                self._selected_capsule_ids = {capsule_id}
                self._selected_folder_ids.clear()
            self._capsule_selection_anchor = index
        else:
            self._target_index = index
            path = self._target_paths[index]
            if path not in self._selected_target_paths:
                self._selected_target_paths = {path}
                self._selected_pending_folders.clear()
            self._target_selection_anchor = index
        self._target_focused = True
        self._emit_target_state()
        self.requestVideoThumbnail(index)

    @Slot(int, result=bool)
    def startSelectedViewer(self, index: int) -> bool:
        if self._view_mode != "capsules" or not 0 <= index < len(self._capsules):
            return False
        clicked = self._capsules[index]
        selected = self._ordered_selected_capsules()
        if clicked.capsule_id not in self._selected_capsule_ids:
            selected = [clicked]
        self._clear_focus_orders()
        self._viewer_capsule_ids = [
            capsule.capsule_id
            for capsule in self._ordered_capsules_for_focus(selected)
            if capsule.capsule_id in self._revealed
            and self._capsule_kind(capsule) == "image"
        ]
        if not self._viewer_capsule_ids:
            return False
        first_id = (
            clicked.capsule_id
            if clicked.capsule_id in self._viewer_capsule_ids
            else self._viewer_capsule_ids[0]
        )
        self._capsule_index = next(
            item
            for item, capsule in enumerate(self._capsules)
            if capsule.capsule_id == first_id
        )
        self._target_focused = True
        self._emit_target_state()
        return True

    def _move_viewer(self, step: int) -> None:
        # Drop IDs from an invalidated or changed host while retaining the
        # original selected-viewer order and without changing its selection.
        known = {item.capsule_id for item in self._capsules}
        self._viewer_capsule_ids = [cid for cid in self._viewer_capsule_ids if cid in known]
        if not self._viewer_capsule_ids or self._view_mode != "capsules":
            self._navigate_target(step, from_viewer=True)
            return
        if not self._begin_target_navigation():
            return
        capsule = self._current_capsule()
        current = (
            self._viewer_capsule_ids.index(capsule.capsule_id)
            if capsule and capsule.capsule_id in self._viewer_capsule_ids
            else (-1 if step > 0 else 0)
        )
        target_id = self._viewer_capsule_ids[(current + step) % len(self._viewer_capsule_ids)]
        self._navigate_to_capsule(
            target_id, preserve_selection=True, auto_reveal=True, from_viewer=True,
        )

    @Slot()
    def viewerPrevious(self) -> None:
        self._move_viewer(-1)

    @Slot()
    def viewerNext(self) -> None:
        self._move_viewer(1)

    @Slot()
    def showTargetGrid(self) -> None:
        if self.targetCount > 1 or self._organization is not None or self.pendingTreeReady:
            was_focused = self._target_focused
            self._cancel_focus_navigation()
            if self._reveal_active and self._reveal_focus_mode:
                self.interruptRevealProcess()
            token = ""
            if self._view_mode == "capsules":
                current = self._current_capsule()
                if current is not None:
                    token = current.capsule_id
                    if was_focused and self._organization is not None:
                        parent = self._organization.parent(token)
                        if parent in self._organization.children:
                            self._organization.current = parent
            elif 0 <= self._target_index < len(self._target_paths):
                path = self._target_paths[self._target_index]
                token = str(path)
                if was_focused and self.pendingTreeReady:
                    parent = self._pending_tree.parent(token)
                    if parent in self._pending_tree.children:
                        self._pending_tree.current = parent
            self._target_focused = False
            self._clear_focus_orders()
            self._emit_target_state()
            if was_focused:
                self.gridViewportRequested.emit("focus-return", token)

    def _visible_capsule_ids(self) -> list[str]:
        if not self._organization:
            return [c.capsule_id for c in self._capsules]
        return [r["itemId"] for r in self._target_model._rows if r["sourceKind"] == "capsule"]

    @Property(bool, notify=stateChanged)
    def organizationReady(self) -> bool:
        return self._view_mode == "capsules" and self._organization is not None and not self._organization.error

    @Property("QVariantList", notify=stateChanged)
    def folderBreadcrumbs(self) -> list[dict]:
        org = self._pending_tree if self.pendingTreeReady else self._organization
        if not org:
            return []
        return [{"id": t, "name": org.folders.get(t, "TARGET")} for t in org.ancestry(org.current)]

    @Property("QVariantList", notify=stateChanged)
    def folderChoices(self) -> list[dict]:
        org = self._organization
        if not org:
            return []
        result = [{"id": ROOT, "name": "TARGET"}]
        for token in org.folders:
            name = " / ".join(org.folders.get(t, "TARGET") for t in org.ancestry(token))
            result.append({"id": token, "name": name})
        return result

    @Property(str, notify=stateChanged)
    def currentFolderId(self) -> str:
        return self._pending_tree.current if self.pendingTreeReady else (self._organization.current if self._organization else ROOT)

    @Property(str, notify=stateChanged)
    def gridScopeKey(self) -> str:
        folder = (
            self._organization.current if self._view_mode == "capsules" and self._organization
            else self._pending_tree.current if self._view_mode == "targets" and self.pendingTreeReady
            else ROOT
        )
        return json.dumps([
            self._view_mode, self._host_grid_session,
            self._pending_grid_session if self._view_mode == "targets" else "",
            folder,
        ], separators=(",", ":"))

    @Property(str, notify=stateChanged)
    def gridSort(self) -> str:
        return self._organization.sort_mode if self._organization else self._grid_sort

    @Property(bool, notify=stateChanged)
    def canUndoLayout(self) -> bool:
        return bool(self._organization and self._organization.undo_stack)

    @Property(bool, notify=stateChanged)
    def canRedoLayout(self) -> bool:
        return bool(self._organization and self._organization.redo_stack)

    @Property(str, notify=stateChanged)
    def clipboardMode(self) -> str:
        return self._organization.clipboard[0] if self._organization else ""

    @Property(bool, notify=stateChanged)
    def clipboardProtected(self) -> bool:
        if not self._organization:
            return False
        ids = set(self._clipboard_capsules())
        return any(c.encrypted for c in self._capsules if c.capsule_id in ids)

    @Slot(int, result=int)
    def rowForCapsule(self, index: int) -> int:
        return next((i for i,r in enumerate(self._target_model._rows) if r["itemIndex"] == index), -1)

    def _refresh_fast_layout_capability(self, info=None):
        # Only the native adapter can authorize bounded storage. The cached
        # result avoids checking a multi-GB HOST for every drag.
        from . import layout_storage
        probe=getattr(layout_storage,"can_fast_save_layout",None)
        try:
            self._layout_fast=bool(self._host_path and probe and probe(self._host_path,info))
        except (OSError,TwistedMirrorError,ValueError):
            self._layout_fast=False

    def _apply_layout_index(self, index: CapsuleIndex) -> None:
        current=self.currentCapsuleId
        self._capsule_index_data=index
        self._capsules=list(index.inspections)
        self._capsule_index=next((i for i,c in enumerate(self._capsules) if c.capsule_id==current),self._capsule_index)
        self._host_stat=self._host_path.stat()
        png=index.png_info
        self._refresh_fast_layout_capability(png)
        size_text=f"{png.width} × {png.height} · " if png.width else ""
        self._host_details=(f"{png.label} · {size_text}{png.size:,} bytes · {len(png.records)} records"
                            + (" · Animated" if png.animated else "") + (" · Read-only" if png.read_only_reason else ""))

    @Property(bool, notify=stateChanged)
    def layoutDirty(self) -> bool:
        return bool(self._organization and self._organization.dirty)

    @Property(bool, notify=stateChanged)
    def layoutSaving(self) -> bool:
        return self._layout_saving

    @Property(bool, notify=stateChanged)
    def layoutFastSave(self) -> bool:
        return bool(self._layout_fast and self._organization and not self._organization.require_full_save)

    @Property(bool, notify=stateChanged)
    def layoutAvailable(self) -> bool:
        # The organization belongs to the loaded HOST, not to whichever
        # TARGET view (embedded or pending files) is currently displayed.
        return bool(self._host_path and self.hasCapsule and
                    self._organization and not self._organization.error)

    @Property(bool, notify=stateChanged)
    def layoutCanSave(self) -> bool:
        return bool(self.layoutAvailable and self.hostWritable and
                    (self.layoutDirty or self.legacyLayoutImported) and
                    (not self.operationActive or self._layout_saving))

    @Property(bool, notify=stateChanged)
    def layoutSaveFailed(self) -> bool:
        return self._layout_save_failed

    @Property(bool, notify=stateChanged)
    def layoutEditable(self) -> bool:
        return bool(self.organizationReady and self.hostWritable and
                    (not self.operationActive or self._layout_saving) and not self._layout_leave_waiting)

    @Property(str, notify=stateChanged)
    def layoutSaveStatus(self) -> str:
        if not self.hasCapsule:
            return ""
        if not self.layoutAvailable:
            return "Layout unavailable"
        if self._layout_saving:
            return "Saving · newer edits" if self._organization.revision != self._layout_saving_revision else "Saving layout…"
        if self._layout_save_failed:
            # Undo may return to the saved snapshot after a failed commit.
            # Do not advertise a retry when nothing can be saved.
            if self.hostWritable and (self.layoutDirty or self.legacyLayoutImported):
                return "Layout save failed · retry"
            return "Layout save failed"
        if not self.hostWritable:
            return "Layout read-only"
        if self.layoutDirty:
            return "Unsaved layout · verified save needed" if self._organization.require_full_save else "Unsaved layout"
        if self.legacyLayoutImported:
            return "Legacy layout imported"
        return "Layout saved"

    @Property(bool, notify=stateChanged)
    def legacyLayoutImported(self) -> bool:
        return bool(self._organization and self._organization.imported_legacy)

    def _layout_auto_enabled(self):
        if not self._organization or not self._host_path or self._organization.require_full_save:
            return False
        mode=self._settings.layout_save_mode
        return mode=="auto" or (mode=="smart" and (self._layout_fast or self._host_stat.st_size<=32*1024*1024))

    def _schedule_layout_autosave(self):
        self._layout_autosave_timer.stop()
        if self.layoutDirty and self._layout_auto_enabled() and not self._layout_save_failed:
            self._layout_autosave_timer.start(self._settings.layout_autosave_delay_ms)

    def _layout_autosave_due(self):
        if not self.layoutDirty or not self._layout_auto_enabled() or self._layout_save_failed:
            return
        if self._layout_saving:
            self._layout_save_queued=True
            self.stateChanged.emit()
            return
        if self.operationActive or self._layout_leave_action is not None:
            self._layout_autosave_timer.start(self._settings.layout_autosave_delay_ms)
            return
        self.saveLayout()

    @Property(bool, notify=stateChanged)
    def layoutRebaseAvailable(self) -> bool:
        return bool(self.layoutDirty and self._layout_save_failed and not self.operationActive
                    and self._organization and self._host_path)

    @Slot()
    def reloadAndKeepLayout(self):
        if not self.layoutRebaseAvailable:
            return
        from .layout_storage import host_signature
        org=self._organization
        path=self._host_path
        previous={c.capsule_id:c.manifest for c in self._capsules}
        self._layout_autosave_timer.stop()
        self.previewInvalidated.emit(path.as_uri())
        def perform():
            before=host_signature(path)
            index=build_capsule_index(path,max_payload_bytes=org.max_payload_bytes,verify_payload=True)
            after={c.capsule_id:c.manifest for c in index.inspections}
            if after!=previous or any(c.status=="corrupt" for c in index.inspections):
                raise TwistedMirrorError("HOST capsule identities or contents changed. The unsaved draft has been retained; cannot safely rebase.")
            latest=Organization(path,list(after),info=index.png_info,deferred=True,max_payload_bytes=org.max_payload_bytes)
            if latest.error:
                raise TwistedMirrorError("Cannot rebase an invalid embedded layout. "+latest.error)
            if host_signature(path)!=before:
                raise TwistedMirrorError("HOST changed during reload. Unsaved draft retained.")
            return latest,index
        def completed(result):
            latest,index=result
            org.rebase_from(latest)
            self._apply_layout_index(index)
            self._layout_save_failed=False
            self._emit_target_state()
            if org.dirty:
                self.messageRequested.emit("TARGET layout","Reloaded the HOST without discarding your draft. Save Layout will do a fully verified commit of this draft.")
        self._run_task("Reloading HOST while retaining unsaved layout…",perform,completed)

    @Slot()
    def embedLegacyLayout(self) -> None:
        if self.legacyLayoutImported:
            self.saveLayout()

    @Slot()
    def saveLayout(self) -> None:
        if not self._organization or self._organization.error or not self.hostWritable:
            self._layout_leave_waiting=False
            self._layout_leave_action=None
            self.messageRequested.emit("TARGET layout","This HOST layout cannot be saved. See Diagnostics.")
            return
        if self._layout_saving:
            if self.layoutDirty:
                self._layout_save_queued=True
                self.stateChanged.emit()
            return
        if self.operationActive:
            self.messageRequested.emit("TARGET layout","Finish the current operation before saving the layout.")
            self._layout_leave_waiting=False
            self._layout_leave_action=None
            return
        org=self._organization
        if not org.dirty and not org.imported_legacy:
            self._finish_layout_leave()
            return
        self._layout_autosave_timer.stop()
        self._layout_save_failed=False
        self._layout_save_queued=False
        self._layout_saving=True
        self._layout_saving_revision=org.revision
        draft=org.working_copy()
        current_index=self._capsule_index_data if self._layout_fast and not org.require_full_save else None
        # A full replacement may need to release a Windows media handle.
        # Never invalidate preview just for moving a card in memory.
        if not self._layout_fast or org.require_full_save:
            self.previewInvalidated.emit(self._host_path.as_uri())
        def perform():
            index=draft._save(current_index=current_index)
            return draft,index
        def completed(result):
            saved,index=result
            org.mark_saved_from(saved)
            self._apply_layout_index(index)
            self._layout_saving=False
            self._layout_saving_revision=-1
            if org.legacy_cleanup_warning:
                self.messageRequested.emit("TARGET layout",org.legacy_cleanup_warning)
                org.legacy_cleanup_warning=""
            queued=self._layout_save_queued
            self._layout_save_queued=False
            self._emit_target_state()
            if self._layout_leave_waiting:
                if org.dirty:
                    QTimer.singleShot(0,self.saveLayout)
                else:
                    self._finish_layout_leave()
            elif org.dirty and queued:
                QTimer.singleShot(0,self.saveLayout)
            elif org.dirty:
                self._schedule_layout_autosave()
        def failed():
            self._layout_saving=False
            self._layout_saving_revision=-1
            self._layout_save_failed=True
            self._layout_save_queued=False
            self._layout_leave_waiting=False
            self._layout_leave_action=None
            self._emit_target_state()
        self._run_task("Storing and verifying embedded TARGET layout…",perform,completed,on_failure=failed)

    def _request_layout_leave(self, description, action, *, allow_save=True):
        self._layout_autosave_timer.stop()
        if self._layout_saving or self.operationActive:
            self.messageRequested.emit("TARGET layout","Finish the current operation before "+description+".")
            return False
        if not self.layoutDirty:
            action()
            return True
        self._layout_leave_action=action
        self._layout_leave_allow_save=allow_save
        self._layout_leave_waiting=False
        self.layoutLeaveRequested.emit(description,allow_save)
        return False

    @Slot(str)
    def resolveLayoutLeave(self, choice: str):
        action=self._layout_leave_action
        if action is None or self._layout_leave_waiting:
            return
        if choice=="save" and self._layout_leave_allow_save:
            self._layout_leave_waiting=True
            self.saveLayout()
        elif choice=="discard":
            self._layout_leave_action=None
            self._organization.discard_unsaved()
            self._layout_save_failed=False
            self._emit_target_state()
            action()
        else:
            self._layout_leave_action=None
            self._schedule_layout_autosave()
            self.stateChanged.emit()

    def _finish_layout_leave(self):
        if self.layoutDirty or not self._layout_leave_waiting:
            return
        action=self._layout_leave_action
        self._layout_leave_action=None
        self._layout_leave_waiting=False
        self.stateChanged.emit()
        if action is not None:
            QTimer.singleShot(0,action)

    @Slot(result=bool)
    def requestWindowClose(self):
        if self.operationActive:
            self.messageRequested.emit("TARGET layout","Wait for the current operation to finish before closing.")
            return False
        if not self.layoutDirty:
            return True
        self._request_layout_leave("close Twisted Mirror",self.layoutCloseApproved.emit)
        return False

    @Slot(int)
    def requestMetadata(self,index: int):
        if not self._host_path or self.operationActive:
            return
        cid=self._capsules[index].capsule_id if 0<=index<len(self._capsules) else ""
        def open_window():
            new_index=next((i for i,c in enumerate(self._capsules) if c.capsule_id==cid),-1)
            self.metadataOpenRequested.emit(self._host_path.as_uri(),self.manifestChunkIndex(new_index) if new_index>=0 else -1)
        self._request_layout_leave("open the metadata editor",open_window)

    def _layout_action(self, action) -> None:
        if not self.layoutEditable:
            if self.organizationReady and not self.hostWritable:
                self.messageRequested.emit("TARGET organization","This HOST is read-only. See Diagnostics.")
            return
        org=self._organization
        before=org.revision
        try:
            action(org)
        except (TwistedMirrorError,OSError,ValueError) as exc:
            self.messageRequested.emit("TARGET organization",str(exc))
        self._sync_target_model()
        visible=self._visible_capsule_ids()
        current=self._current_capsule()
        if not current or current.capsule_id not in visible:
            self._capsule_index=next((i for i,c in enumerate(self._capsules) if visible and c.capsule_id==visible[0]),-1)
        self._emit_target_state()
        if org.revision!=before:
            self._schedule_layout_autosave()

    @Slot(str)
    def setGridSort(self, mode: str) -> None:
        if mode in {"manual", "name", "type", "size", "lock"}:
            self._capsule_selection_anchor = -1
            self._layout_action(lambda o: o.set_sort_mode(mode))

    @Slot(str)
    def createFolder(self, name: str) -> None:
        self._layout_action(lambda o: o.create(name))

    @Slot(str, str)
    def renameFolder(self, token: str, name: str) -> None:
        self._layout_action(lambda o: o.rename(token, name))

    @staticmethod
    def _folder_viewport_request(tree, old: str, destination: str) -> tuple[str, str] | None:
        if old == destination:
            return None
        ancestry = tree.ancestry(old)
        if destination in ancestry:
            position = ancestry.index(destination)
            if position + 1 < len(ancestry):
                return "folder-up", ancestry[position+1]
        return "folder-enter", ""

    @Slot(str)
    def openFolder(self, token: str) -> None:
        if self.pendingTreeReady:
            if token in self._pending_tree.children and not self.operationActive:
                request = self._folder_viewport_request(self._pending_tree, self._pending_tree.current, token)
                self._pending_tree.current=token
                self._target_focused=False
                self._selected_target_paths.clear()
                self._selected_pending_folders.clear()
                self._select_pending_current()
                self._emit_target_state()
                if request:
                    self.gridViewportRequested.emit(*request)
            return
        org = self._organization
        if org and token in org.children and (not self.operationActive or self._layout_saving):
            request = self._folder_viewport_request(org, org.current, token)
            org.current = token
            self._target_focused = False
            self._capsule_selection_anchor = -1
            self._selected_capsule_ids.clear()
            self._selected_folder_ids.clear()
            self._sync_target_model()
            visible = self._visible_capsule_ids()
            self._capsule_index = next((i for i,c in enumerate(self._capsules) if visible and c.capsule_id == visible[0]), -1)
            self._emit_target_state()
            if request:
                self.gridViewportRequested.emit(*request)

    @Slot()
    def openParentFolder(self) -> None:
        if self.pendingTreeReady:
            self.openFolder(self._pending_tree.parent(self._pending_tree.current))
            return
        if self._organization:
            self.openFolder(self._organization.parent(self._organization.current))

    @Slot(str)
    def dissolveFolder(self, token: str) -> None:
        self._layout_action(lambda o: o.dissolve(token))

    @Slot(str)
    def selectFolderContents(self, token: str) -> None:
        if self._organization and token in self._organization.folders:
            self._selected_folder_ids.add(token)
            self._selected_capsule_ids.update(self._organization.descendants(token))
            self._emit_target_state()

    @Slot(str)
    def toggleFolderSelection(self, token: str) -> None:
        if self.pendingTreeReady:
            tree=self._pending_tree
            if token not in tree.folders:
                return
            contents=set(tree.descendants(token))
            if token in self._selected_pending_folders or (contents and contents<=self._selected_target_paths):
                self._selected_target_paths.difference_update(contents)
                self._selected_pending_folders={t for t in self._selected_pending_folders if token not in tree.ancestry(t)}
            else:
                self._selected_pending_folders.add(token)
                self._selected_target_paths.update(contents)
            self._emit_target_state()
            return
        org = self._organization
        if not org or token not in org.folders:
            return
        contents = set(org.descendants(token))
        if token in self._selected_folder_ids or (contents and contents <= self._selected_capsule_ids):
            self._selected_capsule_ids.difference_update(contents)
            self._selected_folder_ids = {t for t in self._selected_folder_ids if token not in org.ancestry(t)}
        else:
            self._selected_folder_ids.add(token)
            self._selected_capsule_ids.update(contents)
        self._emit_target_state()

    @Slot(str)
    def prepareFolderContext(self, token: str) -> None:
        if self.pendingTreeReady:
            if token in self._pending_tree.folders:
                contents=set(self._pending_tree.descendants(token))
                if token not in self._selected_pending_folders and not (contents and contents<=self._selected_target_paths):
                    self._selected_target_paths=contents
                    self._selected_pending_folders={token}
                    self._emit_target_state()
            return
        org = self._organization
        if not org or token not in org.folders:
            return
        contents = set(org.descendants(token))
        if token not in self._selected_folder_ids and not (contents and contents <= self._selected_capsule_ids):
            self._selected_capsule_ids.clear()
            self._selected_folder_ids.clear()
            self.selectFolderContents(token)

    @Property(bool, notify=stateChanged)
    def hasLayoutSelection(self) -> bool:
        return bool(self._selected_capsule_ids or self._selected_folder_ids)

    @Property(str, notify=stateChanged)
    def selectedLayoutToken(self) -> str:
        items = self._layout_selection()
        return items[0] if len(items) == 1 else ""

    @Property(str, notify=stateChanged)
    def selectedFolderToken(self) -> str:
        if self.pendingTreeReady:
            return next(iter(self._selected_pending_folders)) if len(self._selected_pending_folders)==1 else ""
        token = self.selectedLayoutToken
        return token if self._organization and token in self._organization.folders else ""

    @Property(str, notify=stateChanged)
    def selectedFolderName(self) -> str:
        if self.pendingTreeReady:
            return self._pending_tree.folders.get(self.selectedFolderToken,"")
        return self._organization.folders.get(self.selectedFolderToken, "") if self._organization else ""

    def _layout_selection(self) -> list[str]:
        org = self._organization
        if not org:
            return []
        ordered = [t for t in org.children.get(org.current, []) if t in self._selected_folder_ids or t in self._selected_capsule_ids]
        ordered += [t for t in self._selected_folder_ids if t not in ordered]
        ordered += [t for t in self.selectedCapsuleIds if t not in ordered]
        return org.top_items(ordered)

    def _clipboard_capsules(self) -> list[str]:
        org = self._organization
        return list(dict.fromkeys(cid for t in org.clipboard[1]
            for cid in (org.descendants(t) if t in org.folders else [t]))) if org else []

    def _drag_items(self, token: str) -> list[str]:
        org = self._organization
        if org and token in org.folders:
            if token in self._selected_folder_ids:
                return self._layout_selection()
            return [token]
        return self._layout_selection() if token in self._selected_capsule_ids else [token]

    @Slot(int, result="QVariantMap")
    def gridRowSnapshot(self, row: int) -> dict:
        return self._target_model.row_snapshot(row)

    @Slot(str, result=int)
    def gridRowForToken(self, token: str) -> int:
        return self._target_model.row_for_token(token)

    @Slot(str, result="QVariantMap")
    def beginOrganizationDrag(self, source: str) -> dict:
        org = self._organization
        if not self.layoutEditable or not self.targetGridVisible or not org:
            return {}
        if source not in org.children.get(org.current, []):
            return {}
        items = self._drag_items(source)
        if not items:
            return {}
        return {"source": source, "items": items, "folder": org.current,
                "organization": str(id(org)), "revision": org.revision,
                "order_epoch": self._target_model.order_epoch}

    def _drag_session_valid(self, session: dict) -> bool:
        org = self._organization
        return bool(
            org and self.layoutEditable and self.targetGridVisible
            and session.get("organization") == str(id(org))
            and session.get("revision") == org.revision
            and session.get("order_epoch") == self._target_model.order_epoch
            and session.get("folder") == org.current
            and session.get("source") in org.children.get(org.current, [])
            and session.get("items")
            and all(token in org.ids or token in org.folders for token in session["items"])
        )

    @Slot("QVariantMap", result=bool)
    def organizationDragValid(self, session: dict) -> bool:
        return self._drag_session_valid(session)

    @Slot("QVariantMap", str, bool, bool, result="QVariantMap")
    def previewOrganizationDrop(self, session: dict, anchor: str, after: bool, into: bool) -> dict:
        """Resolve a stable drop anchor in the canonical manual model.

        Only the geometric hit (anchor+side) comes from QML. The payload is
        snapshotted at press; no live delegate or current selection is needed.
        """
        if not self._drag_session_valid(session):
            return {}
        org = self._organization
        items = session["items"]
        if into:
            if anchor not in org.children:
                return {}
            if any(token in org.folders and token in org.ancestry(anchor) for token in items):
                return {}
            return {"target": anchor, "into": True, "anchor": anchor, "after": False}
        if org.sort_mode != "manual":
            return {}
        categories = {token in org.folders for token in items}
        # A mixed payload cannot be a contiguous insertion in a partitioned grid.
        # It can still be moved into a folder or onto an ancestor breadcrumb.
        if len(categories) != 1:
            return {}
        is_folder = next(iter(categories))
        peers = org.children.get(org.current, [])
        if anchor and anchor not in peers:
            return {}
        gap = peers.index(anchor) + int(after) if anchor else len(peers)
        category = [token for token in peers if (token in org.folders) == is_folder]
        # Count only same-category peers before the pre-removal gap. This
        # clamps cross-category drops to the true partition boundary.
        category_gap = sum((token in org.folders) == is_folder for token in peers[:gap])
        if category_gap < len(category):
            before = category[category_gap]
            line_card = before
            line_after = False
        else:
            before = (next((token for token in peers if token not in org.folders), "")
                      if is_folder else "")
            line_card = category[-1] if category else ""
            line_after = True
        return {"target": before, "into": False, "lineCard": line_card,
                "after": line_after, "anchor": anchor, "anchorAfter": after}

    @Slot("QVariantMap", str, bool, bool, result=bool)
    def commitOrganizationDrag(self, session: dict, anchor: str, after: bool, into: bool) -> bool:
        result = self.previewOrganizationDrop(session, anchor, after, into)
        if not result:
            return False
        org = self._organization
        revision = org.revision
        dest = result["target"] if into else org.current
        before = "" if into else result["target"]
        self._layout_action(lambda o: o.move(session["items"], dest, before))
        return org.revision != revision

    @Slot(str, str, bool)
    def dropOrganizationItem(self, source: str, target: str, into: bool) -> None:
        # Keep the existing callable for any external invocation, but use the
        # same stable validation and category-aware semantics as the Grid.
        self.commitOrganizationDrag(self.beginOrganizationDrag(source), target, False, into)

    @Slot(str, str)
    def moveFolder(self, token: str, destination: str) -> None:
        self._layout_action(lambda o: o.move([token], destination))

    @Slot(str)
    def moveSelectionToFolder(self, destination: str) -> None:
        items=self._layout_selection()
        self._layout_action(lambda o:o.move(items,destination))

    @Slot(str, int, result=bool)
    def canMoveGridItem(self, token: str, step: int) -> bool:
        org = self._organization
        if not org or org.sort_mode != "manual" or not step or not self.layoutEditable:
            return False
        peers=org.category_tokens(org.parent(token),token)
        if token not in peers:
            return False
        i=peers.index(token)
        return i>0 if step<0 else i<len(peers)-1

    @Slot(str, int)
    def moveGridItem(self, token: str, step: int) -> None:
        if not self.canMoveGridItem(token,step):
            return
        org = self._organization
        parent = org.parent(token)
        peers = org.category_tokens(parent,token)
        i = peers.index(token)
        if step < 0:
            before = peers[i-1]
        else:
            before = peers[i+2] if i+2 < len(peers) else ""
        self._layout_action(lambda o:o.move([token], parent, before))

    @Slot(bool)
    def layoutHistory(self, redo: bool) -> None:
        self._layout_action(lambda o: o.history(redo))

    @Slot(bool)
    def copyLayoutSelection(self, cut: bool) -> None:
        if self.organizationReady and self.hasLayoutSelection:
            self._organization.clipboard = ("cut" if cut else "copy", self._layout_selection())
            self._emit_target_state()

    @Slot(result=str)
    def pasteLayoutSelection(self) -> str:
        org = self._organization
        if not self.layoutEditable:
            return ""
        mode, ids = org.clipboard
        if mode == "copy" and self.operationActive:
            self.messageRequested.emit("Duplicate","Finish saving the layout before duplicating capsule data.")
            return ""
        if mode == "cut":
            def move(o):
                o.move(ids,o.current)
                o.clipboard=("",[])
            self._layout_action(move)
            return ""
        return "copy" if mode == "copy" else ""

    @Slot(str, str)
    def duplicateInHost(self, password: str, confirmation: str) -> None:
        org = self._organization
        if not self.organizationReady or self.operationActive or not self.hostWritable or not org or org.clipboard[0] != "copy":
            return
        tokens = list(org.clipboard[1])
        ids = self._clipboard_capsules()
        capsules = [c for c in self._capsules if c.capsule_id in ids]
        if len(capsules) != len(ids) or any(not self._capsule_accessible(c) for c in capsules):
            self.messageRequested.emit("Duplicate", "Unlock all copied capsules first.")
            return
        if any(c.encrypted for c in capsules) and (not password or password != confirmation):
            self.messageRequested.emit("Duplicate", "Set and confirm a password for protected duplicates. Original protection remains unchanged.")
            return
        host = self._host_path
        destination = org.current
        expected_stat = self._host_stat
        try:
            org._check_writable()
        except TwistedMirrorError as exc:
            self.messageRequested.emit("Duplicate", str(exc))
            return
        if not capsules:
            self._layout_action(lambda o: o.paste_duplicates(tokens, {}, destination))
            return
        passwords = [password if c.encrypted else None for c in capsules]
        options = BuildOptions(self._settings.profile, self._settings.chunk_text_bytes,
                               compression=self._settings.compression, hide_encrypted_details=True,
                               max_target_bytes=self._settings.max_target_bytes, allow_generic=True)
        existing_credentials = dict(self._capsule_passwords)
        existing_keys = dict(self._slot_keys)
        # Close our HOST viewers before the verified replacement (Windows).
        self.previewInvalidated.emit(host.as_uri())
        def perform():
            paths = []
            lock = host.with_name(host.name + ".tm-write.lock")
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError as exc:
                raise TwistedMirrorError("HOST is already being rewritten; close the other instance.") from exc
            os.close(fd)
            try:
                current_stat = host.stat()
                if (current_stat.st_size,current_stat.st_mtime_ns,current_stat.st_ino) != (expected_stat.st_size,expected_stat.st_mtime_ns,expected_stat.st_ino):
                    raise TwistedMirrorError("HOST changed since it was opened. Reload it before copying.")
                fingerprint = sha256_file(host)
                with tempfile.TemporaryDirectory(prefix=".tm-duplicate-", dir=host.parent) as temp:
                    output = Path(temp) / host.name
                    for c in capsules:
                        slot = password_slot_id(c.manifest)
                        path, thumb, _ = self._decode_to_cache(host, c, existing_credentials.get(c.capsule_id), existing_keys.get(slot))
                        paths.append((path, thumb))
                    def place_duplicates(old_ids,new_ids):
                        draft=org.working_copy()
                        if set(old_ids)!=set(draft.ids):
                            raise TwistedMirrorError("HOST capsule identities changed during duplication.")
                        draft.deferred=True
                        draft.paste_duplicates(tokens,dict(zip((c.capsule_id for c in capsules),new_ids,strict=True)),destination)
                        return draft.snapshot()
                    result=embed_images(host,[p for p,t in paths],output,options,
                                        target_passwords=passwords,append_existing=True,verify_after_write=True,
                                        layout_transform=place_duplicates)
                    if sha256_file(host) != fingerprint:
                        raise TwistedMirrorError("HOST changed during duplication. No replacement was made.")
                    org._check_writable()
                    with output.open("rb+") as stream:
                        os.fsync(stream.fileno())
                    os.chmod(output, current_stat.st_mode & 0o777)
                    os.replace(output, host)
                return result
            finally:
                lock.unlink(missing_ok=True)
                for p,t in paths:
                    shutil.rmtree(p.parent, ignore_errors=True)
                    if t:
                        t.unlink(missing_ok=True)
        def complete(result):
            new_ids = result.details["capsule_ids"]
            credentials = dict(existing_credentials)
            credentials.update({cid: p for cid,p in zip(new_ids,passwords,strict=True) if p})
            org.retire_legacy()
            if org.legacy_cleanup_warning:
                self.messageRequested.emit("TARGET layout",org.legacy_cleanup_warning)
            self._pending_host_credentials = (host, credentials)
            self._pending_host_slot_keys = (host, existing_keys)
            self._pending_host_selection = (host, set(new_ids))
            self._pending_folder_restore = destination
            self._pending_clipboard_restore = ("copy", tokens)
            self.operationCompleted.emit("Duplicated capsules", result.message)
            self._load_host(QUrl.fromLocalFile(str(host)))
        self._run_task("Verifying and duplicating capsules into the current HOST…", perform, complete)

    @Slot(int)
    def toggleTargetSelection(self, index: int) -> None:
        if self._view_mode == "capsules":
            if not 0 <= index < len(self._capsules):
                return
            capsule_id = self._capsules[index].capsule_id
            if capsule_id in self._selected_capsule_ids:
                self._selected_capsule_ids.remove(capsule_id)
            else:
                self._selected_capsule_ids.add(capsule_id)
            self._capsule_index = index
            self._capsule_selection_anchor = index
        else:
            if not 0 <= index < len(self._target_paths):
                return
            path = self._target_paths[index]
            if path in self._selected_target_paths:
                self._selected_target_paths.remove(path)
            else:
                self._selected_target_paths.add(path)
            self._target_index = index
            self._target_selection_anchor = index
        self._target_focused = False
        self._emit_target_state()

    @Slot(int)
    def deselectTarget(self, index: int) -> None:
        """Remove one Grid card from selection without changing focus."""

        if self._view_mode == "capsules":
            if not 0 <= index < len(self._capsules):
                return
            self._selected_capsule_ids.discard(self._capsules[index].capsule_id)
        else:
            if not 0 <= index < len(self._target_paths):
                return
            self._selected_target_paths.discard(self._target_paths[index])
        self._target_focused = False
        self._emit_target_state()

    @Slot()
    def selectAllCapsules(self) -> None:
        if self._view_mode == "capsules":
            self._selected_folder_ids = set()
            self._selected_capsule_ids = set(self._visible_capsule_ids())
            if self._organization:
                for t in self._organization.children[self._organization.current]:
                    if t in self._organization.folders:
                        self._selected_folder_ids.add(t)
                        self._selected_capsule_ids.update(self._organization.descendants(t))
        else:
            if self.pendingTreeReady:
                self._selected_target_paths=set(self._pending_tree.descendants(self._pending_tree.current))
                self._selected_pending_folders={t for t in self._pending_tree.children[self._pending_tree.current] if t in self._pending_tree.folders}
            else:
                self._selected_target_paths=set(self._target_paths)
        self._target_focused = False
        self._emit_target_state()

    @Slot()
    def clearCapsuleSelection(self) -> None:
        if self._view_mode == "capsules":
            self._selected_capsule_ids.clear()
            self._selected_folder_ids.clear()
        else:
            self._selected_target_paths.clear()
            self._selected_pending_folders.clear()
        self._emit_target_state()

    @Slot(int, bool)
    def selectTargetRange(self, index: int, additive: bool = False) -> None:
        """Select an inclusive Shift-click range using the last click as anchor."""

        count = self.targetCount
        if not 0 <= index < count:
            return
        anchor = (
            self._capsule_selection_anchor
            if self._view_mode == "capsules"
            else self._target_selection_anchor
        )
        if not 0 <= anchor < count:
            anchor = self.targetIndex if 0 <= self.targetIndex < count else index
        low, high = sorted((anchor, index))
        if self._view_mode == "capsules":
            visible = self._visible_capsule_ids()
            first = self._capsules[anchor].capsule_id
            last = self._capsules[index].capsule_id
            a = visible.index(first) if first in visible else visible.index(last) if last in visible else 0
            b = visible.index(last) if last in visible else a
            values = set(visible[min(a,b):max(a,b)+1])
            if not additive:
                self._selected_capsule_ids.clear()
                self._selected_folder_ids.clear()
            self._selected_capsule_ids.update(values)
            self._capsule_index = index
        else:
            visible=self._visible_pending_paths()
            first=self._target_paths[anchor]
            last=self._target_paths[index]
            if last not in visible:
                return
            a=visible.index(first) if first in visible else visible.index(last)
            b=visible.index(last)
            values=set(visible[min(a,b):max(a,b)+1])
            if not additive:
                self._selected_target_paths.clear()
                self._selected_pending_folders.clear()
            self._selected_target_paths.update(values)
            self._target_index = index
        self._target_focused = False
        self._emit_target_state()

    @Slot(int)
    def prepareContextTarget(self, index: int) -> None:
        """Make a right-clicked card current while preserving an existing group."""

        if self._view_mode == "capsules" and 0 <= index < len(self._capsules):
            capsule_id = self._capsules[index].capsule_id
            if capsule_id not in self._selected_capsule_ids:
                self._selected_capsule_ids = {capsule_id}
                self._selected_folder_ids.clear()
            self._capsule_index = index
            self._capsule_selection_anchor = index
        elif self._view_mode == "targets" and 0 <= index < len(self._target_paths):
            path = self._target_paths[index]
            if path not in self._selected_target_paths:
                self._selected_target_paths = {path}
                self._selected_pending_folders.clear()
            self._target_index = index
            self._target_selection_anchor = index
        else:
            return
        self._target_focused = False
        self._emit_target_state()

    @Slot()
    def cancelOperation(self) -> None:
        if self._cancel_unlock_request():
            self.stateChanged.emit()
            return
        if self._cancel_focus_navigation():
            self.stateChanged.emit()
            return
        if self._reveal_active:
            self.interruptRevealProcess()
            return
        if self._current_task is not None and self._can_cancel:
            self._current_task.context.cancel()

    @Slot(int)
    def selectCapsule(self, index: int) -> None:
        if 0 <= index < len(self._capsules):
            self._capsule_index = index
            self._selected_capsule_ids = {self._capsules[index].capsule_id}
            self._selected_folder_ids.clear()
            self._view_mode = "capsules"
            self._target_focused = True
            self._emit_target_state()

    @Slot(int, bool)
    def setContextTarget(self, index: int, select_only: bool = False) -> None:
        """Make a Grid card current without leaving Grid view."""

        if self._view_mode == "capsules" and 0 <= index < len(self._capsules):
            self._capsule_index = index
            if select_only:
                self._selected_capsule_ids = {self._capsules[index].capsule_id}
                self._selected_folder_ids.clear()
        elif self._view_mode == "targets" and 0 <= index < len(self._target_paths):
            self._target_index = index
            if select_only:
                self._selected_target_paths = {self._target_paths[index]}
                self._selected_pending_folders.clear()
        else:
            return
        self._target_focused = False
        self._emit_target_state()

    @Slot(int, result=int)
    def manifestChunkIndex(self, index: int) -> int:
        if (
            self._capsule_index_data is None
            or not 0 <= index < len(self._capsules)
        ):
            return -1
        capsule_id = self._capsules[index].capsule_id
        return int(self._capsule_index_data.manifest_chunks.get(capsule_id, -1))

    def _embedded_destination(self, suggestion: Path) -> Path:
        folder = self._settings.embedded_output_folder
        return Path(folder) / suggestion.name if folder else suggestion

    @Slot(bool, result=QUrl)
    def suggestedEmbedUrl(self, append_existing: bool = False) -> QUrl:
        if not self._host_path:
            return QUrl()
        retained = len(self._capsules) if append_existing else 0
        count = retained + len(self._target_paths)
        original = original_host_filename(self._host_path, self._capsules)
        path = suggested_embed_output(
            self._host_path, count=max(1, count), original_name=original
        )
        return QUrl.fromLocalFile(str(self._embedded_destination(path)))

    @Slot(result=QUrl)
    def suggestedCleanUrl(self) -> QUrl:
        if not self._host_path:
            return QUrl()
        path = suggested_clean_output(
            self._host_path, max_target_bytes=self._settings.max_target_bytes
        )
        return QUrl.fromLocalFile(str(self._embedded_destination(path)))

    @Slot(int, bool, result=QUrl)
    def suggestedRemoveUrl(self, index: int, remove_all: bool) -> QUrl:
        if not self._host_path:
            return QUrl()
        removed_count = len(self._capsules) if remove_all else max(
            1, self.selectedCapsuleCount
        )
        remaining = max(0, len(self._capsules) - removed_count)
        if remaining == 0:
            path = suggested_clean_output(
                self._host_path, max_target_bytes=self._settings.max_target_bytes
            )
        else:
            original = original_host_filename(self._host_path, self._capsules)
            path = suggested_embed_output(
                self._host_path, count=remaining, original_name=original
            )
        return QUrl.fromLocalFile(str(self._embedded_destination(path)))

    @Slot(int, str, str, str)
    def assignTargetPassword(
        self, index: int, password: str, confirmation: str, scope: str
    ) -> None:
        if scope not in {"all","unassigned","selection"} and not 0<=index<len(self._target_paths):
            self.messageRequested.emit("Embedding password","Choose a pending target file first.")
            return
        if not password:
            self.messageRequested.emit(
                "Embedding password", "Password cannot be empty."
            )
            return
        if password != confirmation:
            self.messageRequested.emit(
                "Embedding password", "The two passwords do not match."
            )
            return
        if scope == "all":
            indices = [
                item
                for item, individual in enumerate(self._target_password_individual)
                if not individual
            ]
        elif scope == "unassigned":
            indices = [
                item
                for item, value in enumerate(self._target_passwords)
                if not value
            ]
        elif scope == "selection":
            indices = [
                item
                for item, path in enumerate(self._target_paths)
                if path in self._selected_target_paths
            ]
            if not indices:
                self.messageRequested.emit(
                    "Embedding password",
                    "Select one or more pending targets in Grid view first.",
                )
                return
        else:
            indices = [index]
        assigned = 0
        for item in indices:
            self._target_passwords[item] = password
            if scope not in {"all", "unassigned"}:
                self._target_password_individual[item] = True
            assigned += 1
        preserved = (
            sum(self._target_password_individual) if scope == "all" else 0
        )
        self._append_log(
            f"Assigned an embedding password to {assigned} target"
            f"{'s' if assigned != 1 else ''}."
            + (
                f" Preserved {preserved} individual override"
                f"{'s' if preserved != 1 else ''}."
                if preserved
                else ""
            )
        )
        self._emit_target_state()

    @Slot(int)
    def clearTargetPassword(self, index: int) -> None:
        if 0 <= index < len(self._target_passwords):
            self._target_passwords[index] = None
            self._target_password_individual[index] = False
            self._emit_target_state()

    @Slot(QUrl, str, str, bool)
    def embed(
        self,
        output_url: QUrl,
        password: str,
        confirmation: str,
        append_existing: bool = False,
    ) -> None:
        if not self._host_path or not self._target_paths:
            self.messageRequested.emit(
                "Embed", "Load a host and at least one target file first."
            )
            return
        if not append_existing and self.layoutDirty:
            self._request_layout_leave("replace the capsule collection",
                lambda:self.embed(output_url,password,confirmation,append_existing))
            return
        layout_snapshot=(self._organization.snapshot() if append_existing and self._organization
                         and not self._organization.error else None)
        # Per-target assignments are authoritative. The privacy toggle is a
        # convenience default, never a reason to discard explicit assignments.
        if password:
            if password != confirmation:
                self.messageRequested.emit("Embed", "The two passwords do not match.")
                return
            self._target_passwords = [
                value or password for value in self._target_passwords
            ]
        output = _local_path(output_url)
        options = BuildOptions(
            profile=self._settings.profile,
            chunk_text_bytes=self._settings.chunk_text_bytes,
            compression=self._settings.compression,
            password=None,
            hide_encrypted_details=(
                self._settings.hide_encrypted_details
                and any(bool(value) for value in self._target_passwords)
            ),
            max_target_bytes=self._settings.max_target_bytes,
            allow_generic=any(item.kind == "generic" for item in self._target_metadata),
        )
        host = self._host_path
        targets = list(self._target_paths)
        passwords = list(self._target_passwords)
        pending=self._pending_tree.clone()
        expected_sources=[(metadata,pending.stamps[path]) for path,metadata in zip(targets,self._target_metadata,strict=True)]
        layout_transform=None
        if pending.folders:
            base=layout_snapshot if append_existing else None
            # Validate combined size and membership before the expensive spool/rewrite.
            try:
                pending.embedded_snapshot(targets,[str(uuid.uuid4()) for _ in targets],base)
            except TwistedMirrorError as exc:
                self.messageRequested.emit("TARGET import",str(exc))
                return
            def layout_transform(old_ids,new_ids):
                return pending.embedded_snapshot(targets,new_ids,base)
        existing_credentials = (
            dict(self._capsule_passwords) if append_existing else {}
        )

        def perform() -> Any:
            return embed_images(
                host,
                targets,
                output,
                options,
                target_passwords=passwords,
                append_existing=append_existing,
                verify_after_write=self._settings.verify_after_write,
                layout_snapshot=layout_snapshot,
                layout_transform=layout_transform,
                expected_sources=expected_sources,
            )

        def completed(result: Any) -> None:
            self._append_log(result.message)
            self.operationCompleted.emit("Embedding complete", result.message)
            credentials = dict(existing_credentials)
            credentials.update(
                {
                    capsule_id: value
                    for capsule_id, value in zip(
                        result.details["capsule_ids"], passwords, strict=True
                    )
                    if value
                }
            )
            self._clear_pending_targets()
            if pending.folders:
                self._pending_host_selection=(Path(result.output_path),set(result.details["capsule_ids"]))
            self._pending_host_credentials = (Path(result.output_path), credentials)
            self._load_host(QUrl.fromLocalFile(str(result.output_path)))

        self._run_task("Embedding target collection and verifying output…", perform, completed)

    def _unlock_request_current(self, request: dict[str, Any]) -> bool:
        return bool(
            self._unlock_request is request
            and self._host_path == request["host"]
            and self._capsule_index_data is request["host_index"]
        )

    def _cancel_unlock_request(self) -> bool:
        request = self._unlock_request
        if request is None:
            return False
        self._unlock_request = None
        task = request.get("task")
        if task is not None and task is self._current_task:
            task.context.cancel()
        return True

    def _new_unlock_request(self, allow_auto_reveal: bool, explicit_id: str = "") -> dict[str, Any]:
        request = {
            "host": self._host_path,
            "host_index": self._capsule_index_data,
            "locked_before": {
                c.capsule_id for c in self._capsules
                if c.encrypted and c.status != "corrupt" and not self._capsule_accessible(c)
            },
            # A privacy preference disabled at either submission or completion
            # suppresses auto reveal. Extraction prerequisite calls also opt out.
            "auto_reveal": bool(allow_auto_reveal and self._settings.reveal_with_unlocks),
            "explicit_id": explicit_id,
            "task": None,
        }
        self._unlock_request = request
        return request

    def _finish_unlock_request(self, request: dict[str, Any]) -> None:
        if self._unlock_request is request:
            self._unlock_request = None
            self._emit_target_state()

    def _run_unlock_task(self, request: dict[str, Any], label: str, perform, completed) -> None:
        generation = self._task_generation
        self._run_task(
            label, perform, completed, tone="yellow", use_context=True,
            cancellable=True,
            on_failure=lambda: self._finish_unlock_request(request),
            on_cancelled=lambda: self._finish_unlock_request(request),
        )
        if self._task_generation != generation + 1 or self._current_task is None:
            self._finish_unlock_request(request)
            return
        request["task"] = self._current_task
        # A synchronous state observer may cancel during task startup.
        if self._unlock_request is not request and request["task"] is self._current_task:
            request["task"].context.cancel()

    def _authenticate_unlock(
        self, request: dict[str, Any], capsule: CapsuleInspection,
        password: str, context: OperationContext, known_slot_key: bytes | None = None,
    ) -> tuple[dict[str, str], dict[str, bytes]]:
        context.check_cancelled()
        if capsule.status == "corrupt":
            raise TwistedMirrorError("The selected capsule is corrupt.")
        slot = password_slot_id(capsule.manifest)
        credentials: dict[str, str] = {}
        keys: dict[str, bytes] = {}
        if capsule.encrypted and slot:
            keys[slot] = (
                known_slot_key if known_slot_key is not None
                else unlock_password_slot(capsule.manifest, password)
            )
        elif capsule.encrypted:
            # Legacy authentication necessarily decodes bytes. Keep them in
            # a private short-lived verification directory, never in the
            # revealed session cache until the normal reveal process runs.
            with tempfile.TemporaryDirectory(prefix="tm-auth-", dir=self._temporary_dir.name) as tmp:
                decode_capsule_to_path(
                    request["host"], Path(tmp) / "verify.bin", password=password,
                    capsule_id=capsule.capsule_id, max_target_bytes=self._settings.max_target_bytes,
                    capsule_index=request["host_index"], context=context,
                )
            credentials[capsule.capsule_id] = password
        context.check_cancelled()
        return credentials, keys

    def _commit_unlock(
        self, request: dict[str, Any], credentials: dict[str, str], keys: dict[str, bytes],
        *, focus_index: int | None = None,
    ) -> None:
        if not self._unlock_request_current(request):
            self._finish_unlock_request(request)
            return
        self._capsule_passwords.update(credentials)
        self._slot_keys.update(keys)
        for capsule in self._capsules:
            if password_slot_id(capsule.manifest) in keys or capsule.capsule_id in credentials:
                self._locked_capsule_ids.discard(capsule.capsule_id)
        newly = {
            capsule.capsule_id for capsule in self._capsules
            if capsule.capsule_id in request["locked_before"] and self._capsule_accessible(capsule)
        }
        if focus_index is not None and 0 <= focus_index < len(self._capsules):
            was_focused = self._target_focused and self._view_mode == "capsules"
            self._capsule_index = focus_index
            self._view_mode = "capsules"
            # Unlocking in an existing Focus session must not silently end
            # it or rebuild its order from newly visible metadata. The
            # automatic reveal preference may still explicitly choose Grid.
            self._target_focused = was_focused
        # Keep the existing unlock behavior: deselect only newly accessible
        # capsules; don't select a new reveal queue or modify the clipboard.
        self._selected_capsule_ids.difference_update(newly)
        self._append_log(f"Unlocked {len(keys)+len(credentials)} password cluster(s); {len(newly)} capsule(s).")
        if not self._unlock_request_current(request):
            self._finish_unlock_request(request)
            return
        automatic = request["auto_reveal"] and self._settings.reveal_with_unlocks
        wanted = set(newly) if automatic else set()
        explicit_id = request["explicit_id"]
        if explicit_id:
            wanted.add(explicit_id)
        pending = [
            capsule for capsule in self._capsules
            if capsule.capsule_id in wanted and self._capsule_accessible(capsule)
            and capsule.capsule_id not in self._revealed
        ]
        # _run_task has cleared busy, but operationActive has remained true
        # via this transition token. Publish the reveal queue immediately,
        # with no idle-state signal between successful auth and auto reveal.
        self._unlock_request = None
        if pending and not self._busy and not self._layout_saving and not self._reveal_active:
            focus = bool(
                explicit_id or (not self._settings.gradual_reveal and self._settings.focused_revealing)
            )
            self._reveal_capsules(pending, focus=focus)
        else:
            self._emit_target_state()

    def _unlock_with_password(
        self, index: int, password: str, *, action_name: str,
        allow_auto_reveal: bool = True, explicit_reveal: bool = False,
    ) -> None:
        if self.operationActive:
            return
        if not self._host_path or not self._capsules:
            self.messageRequested.emit(action_name, "Load a host containing a capsule first.")
            return
        if not 0 <= index < len(self._capsules):
            self.messageRequested.emit(action_name, "Choose a valid capsule.")
            return
        preferred = self._capsules[index]
        if self._capsule_accessible(preferred) and not password:
            self._capsule_index = index
            self._view_mode = "capsules"
            self._target_focused = False
            self._emit_target_state()
            return
        slot_id = password_slot_id(preferred.manifest)
        known_slot_key = self._slot_keys.get(slot_id) if slot_id else None
        effective_password = password or self._capsule_passwords.get(preferred.capsule_id, "")
        if preferred.encrypted and not effective_password and known_slot_key is None:
            self.messageRequested.emit(action_name, "Enter a capsule password in the TARGET header or Lock panel.")
            return
        request = self._new_unlock_request(
            allow_auto_reveal, preferred.capsule_id if explicit_reveal else "",
        )

        def perform(context: OperationContext):
            return self._authenticate_unlock(request, preferred, effective_password, context, known_slot_key)

        def completed(result):
            credentials, keys = result
            self._commit_unlock(request, credentials, keys, focus_index=index)

        self._run_unlock_task(request, "Unlocking the selected embedded target…", perform, completed)

    @Slot(int, str)
    @Slot(int, str, bool)
    def unlockCapsule(self, index: int, password: str, allow_auto_reveal: bool = True) -> None:
        self._unlock_with_password(index, password, action_name="Unlock",
                                   allow_auto_reveal=allow_auto_reveal)

    @Slot(int, str)
    def revealCapsule(self, index: int, password: str) -> None:
        """Compatibility entry point: unlock, then reveal in one action."""
        if password and not (
            0 <= index < len(self._capsules)
            and self._capsule_accessible(self._capsules[index])
        ):
            self._unlock_with_password(index, password, action_name="Unlock", explicit_reveal=True)
            return
        self.revealCapsuleAt(index)

    @Slot(int, str)
    @Slot(int, str, bool)
    def revealFromSidebar(self, index: int, password: str, allow_auto_reveal: bool = True) -> None:
        if not password:
            self.messageRequested.emit(
                "[Un]Lock All", "Enter a password for at least one locked capsule."
            )
            return
        self._unlock_with_password(index, password, action_name="[Un]Lock All",
                                   allow_auto_reveal=allow_auto_reveal)

    @Slot("QVariantMap")
    @Slot("QVariantMap", bool)
    def revealPasswordBatch(self, values: dict[str, Any], allow_auto_reveal: bool = True) -> None:
        if not self._host_path or self.operationActive:
            return
        locked = [c for c in self._capsules if c.encrypted and c.status != "corrupt" and not self._capsule_accessible(c)]
        groups = {}
        for c in locked:
            groups.setdefault(self._group_key(c), c)
        drafts = {str(k): str(v) for k,v in values.items() if v}
        candidates = [(c, drafts.get(key) or drafts.get("all")) for key,c in groups.items()]
        candidates = [(c,pw) for c,pw in candidates if pw]
        if not candidates:
            return
        request = self._new_unlock_request(allow_auto_reveal)

        def perform(context):
            credentials, keys = {}, {}
            for n, (c, pw) in enumerate(candidates, 1):
                context.check_cancelled()
                context.report("unlock", n-1, len(candidates), f"Checking password cluster {n} of {len(candidates)}", "yellow")
                try:
                    matched_credentials, matched_keys = self._authenticate_unlock(request, c, pw, context)
                    credentials.update(matched_credentials)
                    keys.update(matched_keys)
                except OperationCancelledError:
                    raise
                except TwistedMirrorError:
                    continue
            context.check_cancelled()
            if not keys and not credentials:
                raise TwistedMirrorError("Password did not match a locked cluster.")
            return credentials, keys

        def completed(result):
            credentials, keys = result
            self._commit_unlock(request, credentials, keys)

        self._run_unlock_task(request, "Checking password clusters…", perform, completed)

    @Slot(str)
    def reveal(self, password: str) -> None:
        self.revealCapsule(self._capsule_index, password)

    def _choose_reveal_effect(self) -> str:
        effect = self._settings.animation_style
        if effect != "none" and self._settings.random_animation:
            effect = self._random.choice(("crack", "fade"))
        return effect

    def _finish_reveal_process(self, *, interrupted: bool = False) -> None:
        if not self._reveal_active and not interrupted:
            return
        completed = self._reveal_done
        total = self._reveal_total
        skipped = self._reveal_locked_skipped
        self._reveal_active = False
        self._reveal_queue.clear()
        self._reveal_delay_timer.stop()
        self._reveal_countdown_timer.stop()
        self._reveal_countdown_total = 0
        self._reveal_deadline_ms = 0
        self._can_cancel = False
        self._progress_value = completed
        self._progress_maximum = max(total, 1)
        self._progress_tone = "yellow" if interrupted else "green"
        self._status = "Reveal interrupted" if interrupted else "Ready"
        if interrupted:
            self._append_log(f"Reveal interrupted after {completed} of {total} target(s).")
        else:
            suffix = f"; skipped {skipped} locked." if skipped else "."
            self._append_log(f"Revealed {completed} target{'s' if completed != 1 else ''}{suffix}")
            self._reveal_sequence += 1
            self.revealSequenceChanged.emit()
        self._emit_target_state()

    def _tick_reveal_countdown(self) -> None:
        if not self._reveal_active or not self._reveal_delay_timer.isActive():
            self._reveal_countdown_timer.stop()
        self.stateChanged.emit()

    def _schedule_next_reveal(self, generation: int) -> None:
        if not self._reveal_active or generation != self._reveal_generation:
            return
        if not self._reveal_queue:
            self._finish_reveal_process()
            return
        interval = 0
        if self._reveal_focus_mode and self._settings.focused_revealing:
            interval = self._settings.focused_reveal_interval_ms
        elif not self._reveal_focus_mode and self._settings.gradual_reveal:
            interval = self._settings.grid_reveal_interval_ms
        if interval <= 0:
            self._queue_reveal_next(generation)
            return
        self._reveal_countdown_total = interval if self._reveal_focus_mode else 0
        self._reveal_delay_timer.start(interval)
        if self._reveal_focus_mode:
            self._reveal_countdown_timer.start()
        self.stateChanged.emit()

    def _queue_reveal_next(self, generation: int) -> None:
        QTimer.singleShot(
            0, lambda: self._reveal_next()
            if self._reveal_active and generation == self._reveal_generation else None,
        )

    def _cache_revealed_card(self, capsule_id: str, item: tuple[Path, Path | None, Any]) -> str:
        path, thumbnail, metadata = item
        self._revealed[capsule_id] = path
        self._revealed_metadata[capsule_id] = metadata
        if thumbnail:
            self._thumbnails[capsule_id] = thumbnail
        effect = self._choose_reveal_effect()
        self._reveal_effects[capsule_id] = effect
        self._reveal_tokens[capsule_id] = self._reveal_tokens.get(capsule_id, 0) + 1
        return effect

    def _present_revealed_card(self, index: int, effect: str, *, focus: bool) -> None:
        self._emit_target_state()
        self.requestVideoThumbnail(index)
        self.revealItemPresented.emit(
            index, effect, 1.0 if focus else 0.5, not focus,
        )

    def _reveal_next(self) -> None:
        self._reveal_countdown_timer.stop()
        self._reveal_countdown_total = 0
        if not self._reveal_active or self._busy:
            return
        if not self._reveal_queue:
            self._finish_reveal_process()
            return
        capsule = self._reveal_queue.pop(0)
        if not self._host_path:
            self._finish_reveal_process(interrupted=True)
            return
        host = self._host_path
        host_index = self._capsule_index_data
        generation = self._reveal_generation
        if not self._capsule_accessible(capsule):
            self._finish_reveal_process(interrupted=True)
            return
        slot_id = password_slot_id(capsule.manifest)
        slot_key = self._slot_keys.get(slot_id) if slot_id else None
        password = self._capsule_passwords.get(capsule.capsule_id)

        def perform(context: OperationContext) -> tuple[Path, Path | None, Any]:
            return self._decode_to_cache(
                host,
                capsule,
                password,
                slot_key,
                context,
                capsule_index=host_index,
            )

        def completed(item: tuple[Path, Path | None, Any]) -> None:
            if not self._reveal_active or generation != self._reveal_generation:
                self._discard_stale_result(item)
                return
            if (self._host_path != host or self._capsule_index_data is not host_index
                    or capsule not in self._capsules or not self._capsule_accessible(capsule)):
                self._discard_stale_result(item)
                self._finish_reveal_process(interrupted=True)
                return
            capsule_id = capsule.capsule_id
            effect = self._cache_revealed_card(capsule_id, item)
            index = self._capsules.index(capsule)
            # Follow a successfully decoded card instead of the next queued one:
            # interrupted/failed decodes must not move the visible folder.
            # Do not use openFolder(): it resets the user's selection and is
            # disabled while operationActive. Changing current is navigation only.
            org = self._organization
            if (not self._reveal_focus_mode and org is not None
                    and self._settings.gradual_reveal
                    and self._settings.follow_reveal_folders):
                org.current = org.parent(capsule_id)
            # If follow is disabled, reveal off-screen capsules in the background
            # without silently focusing a capsule in a different folder.
            if self._reveal_focus_mode or org is None or org.parent(capsule_id) == org.current:
                self._capsule_index = index
            self._view_mode = "capsules"
            self._target_focused = self._reveal_focus_mode
            self._reveal_done += 1
            self._progress_value = self._reveal_done
            self._progress_maximum = self._reveal_total
            self._progress_tone = "green" if not self._reveal_queue else "blue"
            self._status = f"Revealed {self._reveal_done} of {self._reveal_total}"
            self._present_revealed_card(index, effect, focus=self._reveal_focus_mode)
            self._schedule_next_reveal(generation)

        self._run_task(
            f"Decoding {self._capsule_name(capsule)}…",
            perform,
            completed,
            use_context=True,
            cancellable=True,
            tone="blue",
            on_failure=lambda: self._finish_reveal_process(interrupted=True),
            on_cancelled=lambda: self._finish_reveal_process(interrupted=True),
            allow_during_reveal=True,
        )

    def _reveal_capsules(self, capsules: list[CapsuleInspection], *, focus: bool) -> None:
        if not self._host_path or not capsules:
            return
        if self._busy or self._layout_saving or self.focusNavigationPending or self._unlock_request is not None:
            return
        if self._reveal_active:
            self.messageRequested.emit(
                "Reveal in progress", "Interrupt the current reveal before starting another."
            )
            return
        accessible = [item for item in capsules if self._capsule_accessible(item)]
        pending = [
            item for item in accessible if item.capsule_id not in self._revealed
        ]
        locked = len(capsules) - len(accessible)
        if not accessible:
            self.messageRequested.emit("Reveal", "Unlock the selected capsule first.")
            return
        if not pending:
            self._status = "All chosen targets are already revealed"
            self.stateChanged.emit()
            return
        self._reveal_generation += 1
        generation = self._reveal_generation
        self._reveal_total = len(pending)
        self._reveal_done = 0
        self._reveal_locked_skipped = locked
        self._reveal_focus_mode = bool(
            focus
            and (
                len(pending) == 1
                or (not self._settings.gradual_reveal and self._settings.focused_revealing)
            )
        )
        if self._reveal_focus_mode:
            if not self._target_focused or self._viewer_capsule_ids:
                self._clear_focus_orders()
            pending = self._ordered_capsules_for_focus(pending, use_frozen=self._target_focused)
            by_id = {c.capsule_id: (i, c) for i, c in enumerate(self._capsules)}
            for item in pending:
                self._freeze_folder_order(self._capsule_folder(item.capsule_id), capsules_by_id=by_id)
        self._reveal_queue = list(pending)
        self._reveal_active = True
        self._progress_value = 0
        self._progress_maximum = len(pending)
        self._progress_tone = "blue"
        self._status = f"Revealing 0 of {len(pending)}"
        self._target_focused = self._reveal_focus_mode
        self._emit_target_state()
        self._queue_reveal_next(generation)

    @Slot(int)
    def revealCapsuleAt(self, index: int) -> None:
        if 0 <= index < len(self._capsules):
            self._reveal_capsules([self._capsules[index]], focus=True)

    @Slot()
    def revealSelected(self) -> None:
        self._reveal_capsules(self._ordered_selected_capsules(), focus=True)

    @Slot()
    def revealAllUnlocked(self) -> None:
        self._reveal_capsules(list(self._capsules), focus=False)

    @Slot()
    def interruptRevealProcess(self) -> None:
        if not self._reveal_active:
            return
        self._reveal_generation += 1
        self._reveal_delay_timer.stop()
        self._reveal_countdown_timer.stop()
        if self._current_task is not None and self._busy:
            self._current_task.context.cancel()
            self._task_generation += 1
            self._current_task = None
            self._busy = False
        self._finish_reveal_process(interrupted=True)

    @Slot()
    def interruptFocusedReveal(self) -> None:
        if (
            self._reveal_active
            and self._reveal_focus_mode
            and self._reveal_delay_timer.isActive()
        ):
            self.interruptRevealProcess()

    @Slot(int)
    def hideCapsule(self, index: int) -> None:
        if self.operationActive:
            return
        if 0 <= index < len(self._capsules):
            self._hide_capsule(self._capsules[index].capsule_id)
            self._target_focused = False
            self._emit_target_state()

    @Slot()
    def hideSelectedCapsules(self) -> None:
        if self.operationActive:
            return
        selected = self._ordered_selected_capsules()
        for capsule in selected:
            self._hide_capsule(capsule.capsule_id)
        if selected:
            self._target_focused = False
            self._emit_target_state()

    @Slot()
    def hideAllCapsules(self) -> None:
        self.interruptRevealProcess()
        if self.busy:
            return
        for cid in list(self._revealed):
            self._hide_capsule(cid)
        self._target_focused = False
        self._emit_target_state()

    def _lock_groups(self, capsules: list[CapsuleInspection]) -> None:
        groups = {self._group_key(c) for c in capsules if c.encrypted}
        for c in self._capsules:
            if not c.encrypted or self._group_key(c) not in groups:
                continue
            slot = password_slot_id(c.manifest)
            if slot:
                self._slot_keys.pop(slot, None)
            self._forget_capsule(c.capsule_id)
        self._target_focused = False
        self._emit_target_state()

    @Slot(int)
    def lockCapsule(self, index: int) -> None:
        if not self.operationActive and 0 <= index < len(self._capsules):
            self._lock_groups([self._capsules[index]])

    @Slot()
    def lockSelectedCapsules(self) -> None:
        if not self.operationActive:
            self._lock_groups(self._action_capsules())

    @Slot()
    def lockAllCapsules(self) -> None:
        self.interruptRevealProcess()
        if self.busy:
            return
        self._lock_groups(list(self._capsules))
        self._append_log("Forgot all cached protected capsule passwords and session keys.")

    @Slot(str, str)
    def changeSelectedProtection(self, password: str, confirmation: str) -> None:
        if self._host_path and not self.hostWritable:
            self.messageRequested.emit("Protection", "This host layout is read-only. See Diagnostics.")
            return
        if password != confirmation:
            self.messageRequested.emit(
                "Edit Protection", "The two new passwords do not match."
            )
            return
        if not self._host_path:
            return
        capsules = self._ordered_selected_capsules()
        if not capsules:
            self.messageRequested.emit(
                "Edit Protection", "Choose one or more capsules in Grid view first."
            )
            return
        locked = [item for item in capsules if not self._capsule_accessible(item)]
        if locked:
            self.messageRequested.emit(
                "Edit Protection",
                f"Unlock the selected capsules first; {len(locked)} remain locked.",
            )
            return
        org=self._organization
        layout_snapshot=org.snapshot() if org and not org.error and (org.dirty or org.imported_legacy) else None
        host = self._host_path
        self.previewInvalidated.emit(host.as_uri())
        selected_ids = {item.capsule_id for item in capsules}
        revealed = dict(self._revealed)
        credentials = dict(self._capsule_passwords)
        slot_keys = dict(self._slot_keys)

        def perform() -> Any:
            decoded_paths: dict[str, Path] = {}
            for capsule in capsules:
                path = revealed.get(capsule.capsule_id)
                if path is None:
                    slot_id = password_slot_id(capsule.manifest)
                    path = self._decode_to_cache(
                        host,
                        capsule,
                        credentials.get(capsule.capsule_id),
                        slot_keys.get(slot_id) if slot_id else None,
                    )[0]
                decoded_paths[capsule.capsule_id] = path
            return change_capsule_protection(
                host,
                decoded_paths,
                selected_ids,
                password=password or None,
                hide_encrypted_details=self._settings.hide_encrypted_details,
                max_target_bytes=self._settings.max_target_bytes,
                layout_snapshot=layout_snapshot,
            )

        def completed(result: Any) -> None:
            if org and layout_snapshot is not None:
                org.retire_legacy()
            retained_credentials = {
                key: value
                for key, value in credentials.items()
                if key not in selected_ids
            }
            if password:
                retained_credentials.update(
                    {capsule_id: password for capsule_id in selected_ids}
                )
            remaining_slots = {
                password_slot_id(item.manifest)
                for item in self._capsules
                if item.capsule_id not in selected_ids
            }
            retained_slot_keys = {
                key: value for key, value in slot_keys.items() if key in remaining_slots
            }
            self._pending_host_credentials = (host, retained_credentials)
            self._pending_host_slot_keys = (host, retained_slot_keys)
            self._pending_host_selection = (host, selected_ids)
            self._append_log(result.message)
            self.operationCompleted.emit("Protection updated", result.message)
            self._load_host(QUrl.fromLocalFile(str(host)))

        self._run_task(
            "Rebuilding selected capsule protection…",
            perform,
            completed,
            tone="yellow",
        )

    @staticmethod
    def _available_path(folder: Path, name: str, used=None) -> Path:
        candidate = folder / sanitize_target_filename(name)
        # Treat case-folded names as collisions even on case-sensitive
        # filesystems, so extraction remains portable and never overwrites.
        if used is None:
            used={item.name.casefold() for item in folder.iterdir()}
        if candidate.name.casefold() not in used and not candidate.exists() and not candidate.is_symlink():
            return candidate
        suffix = target_extension(candidate)
        if not suffix or not candidate.name.lower().endswith(suffix):
            suffix = candidate.suffix
        original_suffix = candidate.name[-len(suffix):] if suffix else ""
        base = candidate.name[:-len(suffix)] if suffix else candidate.name
        for number in range(2, 10000):
            alternate = candidate.with_name(
                f"{base} ({number}){original_suffix}"
            )
            if alternate.name.casefold() not in used and not alternate.exists() and not alternate.is_symlink():
                return alternate
        raise TwistedMirrorError(f"Unable to choose a free output name for {name}.")

    def _ordered_selected_capsules(self) -> list[CapsuleInspection]:
        return [
            capsule
            for capsule in self._capsules
            if capsule.capsule_id in self._selected_capsule_ids
        ]

    def _extract_capsules_to_folder(
        self,
        capsules: list[CapsuleInspection],
        folder_url: QUrl,
        *,
        action_name: str,
        password_overrides: dict[str, str] | None = None,
        include_empty_folders: bool = False,
    ) -> None:
        password_overrides = password_overrides or {}
        if not self._host_path or not capsules:
            self.messageRequested.emit(
                action_name, "Choose at least one embedded target first."
            )
            return
        locked = [capsule for capsule in capsules if not self._capsule_accessible(capsule) and capsule.capsule_id not in password_overrides]
        if locked:
            first_id = locked[0].capsule_id
            self._capsule_index = next(
                index
                for index, capsule in enumerate(self._capsules)
                if capsule.capsule_id == first_id
            )
            self._view_mode = "capsules"
            self._target_focused = False
            self._emit_target_state()
            self.messageRequested.emit(
                action_name,
                f"Unlock the selected encrypted targets first; {len(locked)} remain locked.",
            )
            return
        folder=lexical_path(folder_url.toLocalFile() if folder_url.isLocalFile() else str(folder_url))
        org = self._organization
        layout = {c.capsule_id: [(t, org.folders[t]) for t in org.ancestry(org.parent(c.capsule_id)) if t] if org else [] for c in capsules}
        all_folders=[[(t,org.folders[t]) for t in org.ancestry(token) if t]
                     for token in org.folders] if include_empty_folders and org else []

        revealed = dict(self._revealed)
        metadata = dict(self._revealed_metadata)
        slot_keys = dict(self._slot_keys)
        credentials = dict(self._capsule_passwords)
        credentials.update(password_overrides)
        host = self._host_path

        def perform() -> tuple[list[Any], dict[str, tuple[Path, Path | None, Any]]]:
            results: list[Any] = []
            decoded_cache: dict[str, tuple[Path, Path | None, Any]] = {}
            from stat import S_ISDIR
            if not S_ISDIR(checked_stat(folder).st_mode) or folder.resolve()!=folder:
                raise TwistedMirrorError("Extraction requires a normal local directory.")
            destinations = {ROOT: folder}
            assigned = set()
            existing_names={}
            def names_in(parent):
                if parent not in existing_names:
                    names={}
                    for item in parent.iterdir():
                        names.setdefault(item.name.casefold(),set()).add(item.name)
                    existing_names[parent]=names
                return existing_names[parent]
            def destination_for(components):
                parent = folder
                for token, name in components:
                    if token not in destinations:
                        component = sanitize_target_filename(name)
                        candidate = parent / component
                        n = 2
                        existing=names_in(parent)
                        while True:
                            key=(str(parent).casefold(),candidate.name.casefold())
                            aliases=existing.get(candidate.name.casefold(),set())
                            # Reuse an existing exact-name normal folder, as
                            # previous extraction does; allocate distinct names
                            # for case collisions and non-directory entries.
                            if key not in assigned and (not aliases or aliases=={candidate.name}):
                                try:
                                    st=candidate.lstat()
                                except FileNotFoundError:
                                    break
                                if candidate.is_symlink():
                                    raise TwistedMirrorError("Extraction refuses symbolic-link directories.")
                                if unsafe_link(st):
                                    raise TwistedMirrorError("Extraction folder escapes the chosen destination.")
                                if S_ISDIR(st.st_mode):
                                    break
                            candidate=parent/f"{component} ({n})"
                            n+=1
                            if n>10000:
                                raise TwistedMirrorError("Unable to allocate an extraction directory.")
                        candidate.mkdir(exist_ok=True)
                        if (not S_ISDIR(checked_stat(candidate).st_mode)
                                or not candidate.resolve().is_relative_to(folder)
                                or candidate.resolve()!=candidate):
                            raise TwistedMirrorError("Extraction folder escapes the chosen destination.")
                        assigned.add(key)
                        existing.setdefault(candidate.name.casefold(),set()).add(candidate.name)
                        destinations[token]=candidate
                    parent=destinations[token]
                return parent
            # Reserve every folder, including truly empty nodes on Extract All,
            # before writing file paths so a file cannot overwrite a directory.
            for path in all_folders:
                destination_for(path)
            resolved_destinations = {c.capsule_id: destination_for(layout[c.capsule_id]) for c in capsules}
            file_names={directory:set(names_in(directory)) for directory in set(resolved_destinations.values())}
            try:
                for capsule in capsules:
                    if capsule.capsule_id not in revealed:
                        slot_id = password_slot_id(capsule.manifest)
                        item = self._decode_to_cache(
                            host,
                            capsule,
                            credentials.get(capsule.capsule_id),
                            slot_keys.get(slot_id) if slot_id else None,
                        )
                        revealed[capsule.capsule_id] = item[0]
                        metadata[capsule.capsule_id] = item[2]
                        decoded_cache[capsule.capsule_id] = item
                    decoded = DecodedCapsuleFile(
                        path=revealed[capsule.capsule_id],
                        target=metadata[capsule.capsule_id],
                        manifest=capsule.manifest,
                    )
                    destination=resolved_destinations[capsule.capsule_id]
                    if not S_ISDIR(checked_stat(destination).st_mode) or destination.resolve()!=destination or not destination.is_relative_to(folder):
                        raise TwistedMirrorError("Extraction directory changed during the operation.")
                    output = self._available_path(destination, decoded.target.name,file_names[destination])
                    if output.resolve()!=output or not output.is_relative_to(folder):
                        raise TwistedMirrorError("Extraction path escapes the chosen destination.")
                    results.append(write_decoded_file(decoded, output))
                    file_names[destination].add(output.name.casefold())
            except BaseException as exc:
                for path, thumbnail, _ in decoded_cache.values():
                    shutil.rmtree(path.parent, ignore_errors=True)
                    if thumbnail:
                        thumbnail.unlink(missing_ok=True)
                if results:
                    raise TwistedMirrorError(f"{exc} ({len(results)} file(s) already restored.)") from exc
                raise
            return results, decoded_cache

        def completed(result: tuple[list[Any], dict[str, tuple[Path, Path | None, Any]]]) -> None:
            results, decoded_cache = result
            for capsule_id, (path, thumbnail, target) in decoded_cache.items():
                self._revealed[capsule_id] = path
                self._revealed_metadata[capsule_id] = target
                if capsule_id in password_overrides:
                    self._capsule_passwords[capsule_id] = password_overrides[capsule_id]
                self._locked_capsule_ids.discard(capsule_id)
                if thumbnail:
                    self._thumbnails[capsule_id] = thumbnail
            count = len(results)
            self._append_log(
                f"Extracted {count} selected embedded target"
                f"{'s' if count != 1 else ''}."
            )
            paths = "\n".join(str(item.output_path) for item in results)
            self.operationCompleted.emit(
                "Extraction complete",
                f"Restored {count} target{'s' if count != 1 else ''} "
                f"byte-for-byte.\n\n{paths}",
            )
            self._emit_target_state()

        self._run_task(
            f"Restoring {len(capsules)} embedded target"
            f"{'s' if len(capsules) != 1 else ''}…",
            perform,
            completed,
        )

    @Slot(int, QUrl, str)
    def extractCapsuleToFolder(self, index: int, folder_url: QUrl, password: str) -> None:
        if not self._host_path or not 0 <= index < len(self._capsules):
            self.messageRequested.emit("Extract", "Choose a valid embedded target first.")
            return
        capsule = self._capsules[index]
        self._extract_capsules_to_folder([capsule], folder_url, action_name="Extract", password_overrides={capsule.capsule_id:password} if password else {})

    @Slot("QVariantList", QUrl)
    def extractIdsToFolder(self, ids: list[str], folder_url: QUrl) -> None:
        wanted = set(ids)
        capsules = [c for c in self._capsules if c.capsule_id in wanted]
        if len(capsules) != len(wanted):
            self.messageRequested.emit("Extract", "The requested capsule list changed. Select again.")
            return
        self._extract_capsules_to_folder(capsules, folder_url, action_name="Extract Selection")

    @Slot(QUrl)
    def extractSelectedToFolder(self, folder_url: QUrl) -> None:
        self._extract_capsules_to_folder(
            self._ordered_selected_capsules(),
            folder_url,
            action_name="Extract Selected",
        )

    @Slot(QUrl, str)
    def extractToFolder(self, folder_url: QUrl, password: str) -> None:
        self.extractCapsuleToFolder(self._capsule_index, folder_url, password)

    @Slot(QUrl)
    def extractAllToFolder(self, folder_url: QUrl) -> None:
        self._extract_capsules_to_folder(
            list(self._capsules), folder_url, action_name="Extract All",include_empty_folders=True
        )

    @Slot(int, str)
    def verifyCapsuleAt(self, index: int, password: str) -> None:
        if not self._host_path or not 0 <= index < len(self._capsules):
            self.messageRequested.emit("Verify", "Choose a valid capsule first.")
            return
        host = self._host_path
        capsule = self._capsules[index]
        effective_password = password or self._capsule_passwords.get(
            capsule.capsule_id, ""
        )
        slot_id = password_slot_id(capsule.manifest)
        slot_key = self._slot_keys.get(slot_id) if slot_id else None
        if capsule.encrypted and not effective_password and slot_key is None:
            self.messageRequested.emit(
                "Verify", "Unlock this encrypted capsule before verifying it."
            )
            return

        def perform() -> Any:
            return verify_capsule(
                host,
                password=effective_password or None,
                unlocked_slot_key=slot_key,
                capsule_id=capsule.capsule_id,
                max_target_bytes=self._settings.max_target_bytes,
            )

        def completed(result: Any) -> None:
            self._diagnostics = result.message
            self._append_log(result.message)
            self.operationCompleted.emit("Verification complete", result.message)
            self.stateChanged.emit()

        self._run_task("Fully verifying capsule…", perform, completed, tone="yellow")

    @Slot(str)
    def verify(self, password: str) -> None:
        self.verifyCapsuleAt(self._capsule_index, password)

    def _remove_capsule_ids(
        self,
        capsule_ids: set[str],
        output_url: QUrl,
        *,
        remove_all: bool,
    ) -> None:
        if not self._host_path or not self._capsules:
            self.messageRequested.emit("Remove", "Load a host containing capsules first.")
            return
        available_ids = {capsule.capsule_id for capsule in self._capsules}
        selected_ids = available_ids if remove_all else capsule_ids & available_ids
        if not selected_ids:
            self.messageRequested.emit(
                "Remove", "Choose at least one embedded target first."
            )
            return
        host = self._host_path
        requested_output = _local_path(output_url)
        # The UI signals an in-place rewrite by passing the loaded host URL.
        # Explicit controller/CLI destinations remain authoritative.
        rewrite_original = (
            self._settings.rewrite_original_on_removal
            and (output_url.isEmpty() or requested_output == host)
        )
        remaining_count = len(self._capsules) - len(selected_ids)
        if rewrite_original:
            if remaining_count == 0:
                output = suggested_clean_output(
                    host, max_target_bytes=self._settings.max_target_bytes
                )
            else:
                output = suggested_embed_output(
                    host,
                    count=remaining_count,
                    original_name=original_host_filename(host, self._capsules),
                )
        else:
            output = requested_output
        if remaining_count==0 and self.layoutDirty:
            self._request_layout_leave("remove the final capsule and its layout",
                lambda:self._remove_capsule_ids(set(selected_ids),output_url,remove_all=remove_all),
                allow_save=not rewrite_original)
            return
        org=self._organization
        layout_snapshot=(org.snapshot() if remaining_count and org and not org.error and
                         (org.dirty or org.imported_legacy) else None)
        in_place = rewrite_original and output == host
        if rewrite_original:
            self.previewInvalidated.emit(host.as_uri())

        def perform() -> Any:
            if remove_all:
                result = remove_capsules(
                    host,
                    output,
                    max_target_bytes=self._settings.max_target_bytes,
                    in_place=in_place,
                )
            else:
                result = remove_selected_capsules(
                    host,
                    output,
                    selected_ids,
                    max_target_bytes=self._settings.max_target_bytes,
                    in_place=in_place,
                    layout_snapshot=layout_snapshot,
                )
            if rewrite_original and output != host:
                try:
                    host.unlink()
                except OSError as exc:
                    output.unlink(missing_ok=True)
                    raise TwistedMirrorError(
                        f"Could not rename the rewritten host to {output.name}: {exc}"
                    ) from exc
            return result

        def completed(result: Any) -> None:
            self._append_log(result.message)
            self.operationCompleted.emit("Capsule removal complete", result.message)
            remaining_ids = available_ids - selected_ids
            retained_credentials = {
                capsule_id: value
                for capsule_id, value in self._capsule_passwords.items()
                if capsule_id in remaining_ids
            }
            retained_selection = self._selected_capsule_ids & remaining_ids
            remaining_slots = {
                password_slot_id(capsule.manifest)
                for capsule in self._capsules
                if capsule.capsule_id in remaining_ids
            }
            retained_slot_keys = {
                slot_id: key
                for slot_id, key in self._slot_keys.items()
                if slot_id in remaining_slots
            }
            result_path = Path(result.output_path)
            self._pending_host_credentials = (result_path, retained_credentials)
            self._pending_host_slot_keys = (result_path, retained_slot_keys)
            self._pending_host_selection = (result_path, retained_selection)
            if remaining_ids and org and layout_snapshot is not None and rewrite_original:
                org.retire_legacy()
            self._load_host(QUrl.fromLocalFile(str(result_path)))

        label = (
            "Removing all Twisted Mirror chunks…"
            if remove_all
            else "Removing selected Twisted Mirror chunks…"
        )
        self._run_task(label, perform, completed)

    @Slot(QUrl)
    def removeSelectedCapsules(self, output_url: QUrl) -> None:
        self._remove_capsule_ids(
            set(self._selected_capsule_ids), output_url, remove_all=False
        )

    @Slot(QUrl)
    def removeAllCapsules(self, output_url: QUrl) -> None:
        self._remove_capsule_ids(set(), output_url, remove_all=True)

    @Slot(int, QUrl, bool)
    def removeCapsule(self, index: int, output_url: QUrl, remove_all: bool) -> None:
        if remove_all:
            self.removeAllCapsules(output_url)
            return
        if not 0 <= index < len(self._capsules):
            self.messageRequested.emit("Remove", "Choose a valid capsule first.")
            return
        capsule_id = self._capsules[index].capsule_id
        self._selected_capsule_ids = {capsule_id}
        self._remove_capsule_ids({capsule_id}, output_url, remove_all=False)

    @Slot(QUrl)
    def remove(self, output_url: QUrl) -> None:
        self.removeAllCapsules(output_url)

    @Slot("QVariantMap")
    def saveSettings(self, value: dict[str, Any]) -> None:
        try:
            merged = self._settings.as_dict()
            merged.update(dict(value))
            settings = AppSettings.from_mapping(merged)
            self._store.save(settings)
            toolbar_changed = settings.toolbar_order != self._settings.toolbar_order
            self._settings = settings
            if toolbar_changed:
                self.toolbarOrderChanged.emit()
            self._context_guard.set_cooldown_ms(settings.right_click_cooldown_ms)
            self._schedule_layout_autosave()
            self.settingsChanged.emit()
            self._append_log("Settings saved.")
            self._emit_target_state()
        except (OSError, ValueError, TypeError) as exc:
            self.messageRequested.emit("Settings", str(exc))

    @Slot()
    def openCurrentExternal(self) -> None:
        path = self._target_display_path()
        if self.currentTargetKind == "generic":
            self.messageRequested.emit("Open externally", "Generic targets are extract-only.")
            return
        if path is None or not path.is_file():
            self.messageRequested.emit(
                "Open externally", "Reveal or choose an available target file first."
            )
            return
        if self._view_mode != "capsules":
            self._launch_external(path)
            return
        capsule = self._current_capsule()
        if capsule is None or self._revealed.get(capsule.capsule_id) != path:
            return
        self.openExternalCopy(QUrl.fromLocalFile(str(path)))

    @Slot(QUrl)
    def openExternalCopy(self, url: QUrl) -> None:
        path = _local_path(url)
        if path not in self._revealed.values() and path not in self._target_paths and path != self._host_path:
            self.messageRequested.emit("Open externally", "This file is not available in the active session.")
            return
        if any(self._revealed.get(key) == path and value.kind == "generic" for key,value in self._revealed_metadata.items()) or any(file == path and meta.kind == "generic" for file,meta in zip(self._target_paths,self._target_metadata,strict=True)):
            self.messageRequested.emit("Open externally", "Generic targets are extract-only.")
            return
        if path not in self._revealed.values():
            self._launch_external(path)
            return

        stored = next((meta for key,meta in self._revealed_metadata.items() if self._revealed.get(key)==path), None)
        name = sanitize_target_filename(stored.name) if stored else path.name
        def copy() -> Path:
            directory = Path(tempfile.mkdtemp(prefix="external-",dir=self._temporary_dir.name))
            copy_path = directory / name
            shutil.copyfile(path, copy_path)
            return copy_path

        def launch(copy_path: Path) -> None:
            if path in self._revealed.values():
                self._launch_external(copy_path)

        self._run_task("Preparing a separate copy for the default app…", copy, launch)

    @Slot(int)
    def focusInTwistedMirror(self, index: int) -> None:
        if self.operationActive:
            return
        if self._view_mode != "capsules":
            if 0 <= index < len(self._target_paths):
                path = self._target_paths[index]; meta = self._target_metadata[index]
                self.popoutRequested.emit(path.as_uri(), meta.kind, meta.name)
            return
        if not 0 <= index < len(self._capsules):
            return
        capsule = self._capsules[index]
        if not self._capsule_accessible(capsule):
            self.messageRequested.emit("Open internally", "Unlock the target first.")
            return
        cid = capsule.capsule_id
        existing = self._revealed.get(cid)
        if existing:
            meta = self._revealed_metadata[cid]
            self.popoutRequested.emit(existing.as_uri(), meta.kind, meta.name)
            return
        host = self._host_path
        slot = password_slot_id(capsule.manifest)
        def work(context):
            return self._decode_to_cache(host, capsule, self._capsule_passwords.get(cid), self._slot_keys.get(slot), context)
        def ready(item):
            path, thumbs, meta = item
            self._revealed[cid] = path
            self._revealed_metadata[cid] = meta
            if thumbs:
                self._thumbnails[cid] = thumbs
            self._emit_target_state()
            self.popoutRequested.emit(path.as_uri(), meta.kind, meta.name)
        self._run_task("Verifying target for independent viewer…", work, ready, use_context=True, cancellable=True)

    @Slot(int)
    def openSelectionExternal(self, index: int) -> None:
        if self.operationActive:
            return
        if self._view_mode != "capsules":
            if not 0 <= index < len(self._target_paths):
                return
            path = self._target_paths[index]
            paths = self._selected_target_paths if path in self._selected_target_paths else {path}
            for p,meta in zip(self._target_paths,self._target_metadata,strict=True):
                if p in paths and meta.kind != "generic":
                    self._launch_external(p)
            return
        if not 0 <= index < len(self._capsules):
            return
        clicked = self._capsules[index]
        capsules = self._ordered_selected_capsules() if clicked.capsule_id in self._selected_capsule_ids else [clicked]
        host = self._host_path
        def prepare(context):
            outputs, errors, newly = [], [], {}
            for c in capsules:
                context.check_cancelled()
                cid = c.capsule_id
                if not self._capsule_accessible(c):
                    errors.append(self._capsule_name(c) + ": locked")
                    continue
                try:
                    path = self._revealed.get(cid)
                    meta = self._revealed_metadata.get(cid)
                    if not path or meta is None:
                        slot = password_slot_id(c.manifest)
                        path, thumbnail, meta = self._decode_to_cache(host,c,self._capsule_passwords.get(cid),self._slot_keys.get(slot),context)
                        newly[cid] = (path,thumbnail,meta)
                    if meta.kind == "generic":
                        errors.append(meta.name + ": extract-only")
                        continue
                    directory = Path(tempfile.mkdtemp(prefix="external-",dir=self._temporary_dir.name))
                    copy_path = directory / sanitize_target_filename(meta.name)
                    shutil.copyfile(path, copy_path)
                    outputs.append(copy_path)
                except (OSError, TwistedMirrorError) as exc:
                    errors.append(self._capsule_name(c) + ": " + str(exc))
            return outputs, errors, newly
        def launch(result):
            outputs, errors, newly = result
            for cid,(path,thumb,meta) in newly.items():
                self._revealed[cid] = path
                self._revealed_metadata[cid] = meta
                if thumb:
                    self._thumbnails[cid] = thumb
            self._emit_target_state()
            for path in outputs:
                self._launch_external(path)
            if errors:
                self.messageRequested.emit("Open selection", "Skipped:\n" + "\n".join(errors))
        self._run_task("Preparing independent external copies…", prepare, launch, use_context=True, cancellable=True)

    @Slot(int)
    def openCapsuleExternal(self, index: int) -> None:
        if not 0 <= index < len(self._capsules) or self.operationActive:
            return
        capsule = self._capsules[index]
        if not self._capsule_accessible(capsule):
            self.messageRequested.emit("Open externally", "Unlock the archive or document first.")
            return
        if capsule.capsule_id in self._revealed:
            self.openExternalCopy(QUrl.fromLocalFile(str(self._revealed[capsule.capsule_id])))
            return
        host = self._host_path
        if host is None:
            return
        slot = password_slot_id(capsule.manifest)
        password = self._capsule_passwords.get(capsule.capsule_id)
        key = self._slot_keys.get(slot) if slot else None

        def decode(context: OperationContext):
            return self._decode_to_cache(host, capsule, password, key, context)

        def ready(item):
            path, thumbnail, metadata = item
            self._revealed[capsule.capsule_id] = path
            self._revealed_metadata[capsule.capsule_id] = metadata
            if thumbnail:
                self._thumbnails[capsule.capsule_id] = thumbnail
            self._emit_target_state()
            self.openExternalCopy(QUrl.fromLocalFile(str(path)))

        self._run_task("Verifying the selected target…",decode,ready,use_context=True,cancellable=True)

    def _launch_external(self, path: Path) -> None:
        try:
            from PySide6.QtGui import QDesktopServices

            accepted = QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except (ImportError, RuntimeError) as exc:
            self.messageRequested.emit("Open externally", str(exc))
            return
        if not accepted:
            self.messageRequested.emit(
                "Open externally",
                "The operating system did not accept the request. Check the file association.",
            )
        else:
            self._append_log(f"Requested the default application for {path.name}.")

    @Slot(int, bool)
    def saveAudioState(self, volume: int, muted: bool) -> None:
        value = self._settings.as_dict()
        value.update({"audio_volume": volume, "audio_muted": muted})
        try:
            self._settings = AppSettings.from_mapping(value)
            self._store.save(self._settings,automatic=True)
            self.settingsChanged.emit()
        except (OSError, ValueError, TypeError):
            pass

    @Slot(int, int, int, int, float)
    def saveUiState(self, width: int, height: int, x: int, y: int, split: float) -> None:
        value = self._settings.as_dict()
        value.update(
            {
                "window_width": width,
                "window_height": height,
                "window_x": x,
                "window_y": y,
                "split_ratio": split,
            }
        )
        try:
            self._settings = AppSettings.from_mapping(value)
            self._store.save(self._settings,automatic=True)
            self.settingsChanged.emit()
        except (OSError, ValueError, TypeError):
            pass

    @Slot(int, int)
    def saveMetadataWindowState(self, width: int, height: int) -> None:
        value = self._settings.as_dict()
        value.update(
            {"metadata_window_width": width, "metadata_window_height": height}
        )
        try:
            self._settings = AppSettings.from_mapping(value)
            self._store.save(self._settings,automatic=True)
            self.settingsChanged.emit()
        except (OSError, ValueError, TypeError):
            pass
