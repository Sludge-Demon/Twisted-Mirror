"""Embedded TARGET organization; stable capsule IDs, no secret keys or payloads."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Iterable

from .errors import TwistedMirrorError
from .constants import DEFAULT_MAX_TARGET_BYTES
from .layout_storage import MAX_LAYOUT_BYTES, raw_layout, host_signature, replace_layout

ROOT = ""
FOLDER = "folder:"


def _folders_first(items: Iterable[str], folders: dict[str, str]) -> list[str]:
    """Stable partition; manual order is independent within each category."""
    folder_items, capsule_items = [], []
    for token in items:
        (folder_items if token in folders else capsule_items).append(token)
    return folder_items + capsule_items


def sidecar_path(host: Path) -> Path:
    return host.with_name(host.name + ".tm-layout.json")


class Organization:
    """Validated ordered tree, atomic optimistic writes, transaction-level undo.

    Missing capsules are pruned on load, new capsules appear in the root. The
    HOST layout is atomically rewritten and verified; clipboard/history are session-only.
    """

    def __init__(self, host: Path, ids: Iterable[str], *, info=None, on_saved=None, max_payload_bytes=DEFAULT_MAX_TARGET_BYTES, deferred=False):
        self.host = Path(host).resolve()
        self.path = sidecar_path(self.host)  # legacy import only
        self.on_saved = on_saved
        self.deferred = bool(deferred)
        self.revision = 0
        self.saved_revision = 0
        self._dirty = False
        self.require_full_save=False
        self.last_index = None
        self.max_payload_bytes = max_payload_bytes
        self.imported_legacy = False
        self.legacy_cleanup_warning = ""
        self._legacy_fingerprint = None
        self.ids = list(dict.fromkeys(ids))
        self.folders: dict[str, str] = {}
        self.children: dict[str, list[str]] = {ROOT: list(self.ids)}
        self.current = ROOT
        self.sort_modes: dict[str, str] = {}
        self.undo_stack: list[dict] = []
        self.redo_stack: list[dict] = []
        self.clipboard: tuple[str, list[str]] = ("", [])
        self.error = ""
        self._fingerprint = host_signature(self.host)
        try:
            raw = raw_layout(self.host,info)
            # Embedded metadata always wins over a stale sidecar.
            if raw is None and self.path.is_file():
                if self.path.is_symlink() or self.path.stat().st_size>MAX_LAYOUT_BYTES:
                    raise ValueError("Unsafe or oversized legacy layout.")
                raw=self.path.read_bytes()
                self._legacy_fingerprint=hashlib.sha256(raw).hexdigest()
                self.imported_legacy=True
            if raw is not None:
                self._restore(json.loads(raw))
                self._reconcile()
        except (OSError, ValueError, TypeError, RecursionError, KeyError, TwistedMirrorError) as exc:
            self.error = f"Layout not loaded; original HOST/legacy data preserved: {exc}"
            self.folders = {}
            self.children = {ROOT: list(self.ids)}
            self.sort_modes = {}
            self.imported_legacy=False

        self._saved_snapshot = self.snapshot()

    @classmethod
    def from_snapshot(cls, ids, value):
        """Validate a new collection's tree without reading an old HOST/sidecar."""
        org=cls.__new__(cls)
        org.ids=list(ids)
        org.current=ROOT
        try:
            if len(json.dumps(value,ensure_ascii=False,separators=(",",":")).encode("utf-8"))>MAX_LAYOUT_BYTES:
                raise ValueError("TARGET layout exceeds the supported size.")
            org._restore(value)
        except (ValueError,TypeError,KeyError,RecursionError) as exc:
            raise TwistedMirrorError(f"Invalid staged TARGET layout: {exc}") from exc
        return org

    @property
    def dirty(self) -> bool:
        return self._dirty

    def _record_edit(self):
        # Bound drafts before saving, just as previously bounded persisted JSON.
        snapshot=self.snapshot()
        if len(json.dumps(snapshot,ensure_ascii=False,separators=(",",":")).encode("utf-8"))>MAX_LAYOUT_BYTES:
            raise TwistedMirrorError("TARGET layout exceeds the supported size.")
        self.revision+=1
        self._dirty=snapshot!=self._saved_snapshot

    def mark_saved_from(self, saved):
        """Install only the persisted revision, never replace later live edits."""
        self._fingerprint=saved._fingerprint
        self._saved_snapshot=copy.deepcopy(saved._saved_snapshot)
        self.saved_revision=saved.saved_revision
        self._dirty=self.snapshot()!=self._saved_snapshot
        self.imported_legacy=saved.imported_legacy
        self._legacy_fingerprint=saved._legacy_fingerprint
        self.legacy_cleanup_warning=saved.legacy_cleanup_warning
        self.require_full_save=saved.require_full_save

    def rebase_from(self, latest):
        """Keep the live draft, accept disk layout as new baseline after explicit reload."""
        if set(self.ids)!=set(latest.ids) or latest.error:
            raise TwistedMirrorError("Cannot rebase a changed or invalid capsule collection.")
        self._fingerprint=latest._fingerprint
        self._saved_snapshot=copy.deepcopy(latest.snapshot())
        self._dirty=self.snapshot()!=self._saved_snapshot
        self.imported_legacy=latest.imported_legacy
        self._legacy_fingerprint=latest._legacy_fingerprint
        # Revalidate the complete original on the next save, not merely the
        # slot geometry, after an externally changed file has been reloaded.
        self.require_full_save=self._dirty

    def discard_unsaved(self):
        self._restore(self._saved_snapshot)
        self._reconcile()
        self.undo_stack.clear()
        self.redo_stack.clear()
        self.revision+=1
        self.saved_revision=self.revision
        self._dirty=False
        self.require_full_save=False

    def snapshot(self) -> dict:
        return {"version": 1, "folders": dict(self.folders),
                "children": copy.deepcopy(self.children), "sort_modes": dict(self.sort_modes)}

    def _restore(self, value: dict) -> None:
        if not isinstance(value, dict) or value.get("version") != 1:
            raise ValueError("Unsupported layout schema.")
        folders = value.get("folders")
        children = value.get("children")
        if not isinstance(folders, dict) or not isinstance(children, dict):
            raise ValueError("Invalid layout tree.")
        for token, name in folders.items():
            if not isinstance(token, str) or not token.startswith(FOLDER) or not isinstance(name, str) or not self._valid_name(name):
                raise ValueError("Invalid folder record.")
        if set(children) != {ROOT, *folders}:
            raise ValueError("Missing or orphan folder list.")
        seen: set[str] = set()
        for parent, items in children.items():
            if not isinstance(items, list):
                raise ValueError("Invalid folder list.")
            for token in items:
                if not isinstance(token, str) or token in seen or token == ROOT:
                    raise ValueError("Duplicate or invalid item.")
                if token.startswith(FOLDER) and token not in folders:
                    raise ValueError("Unknown folder.")
                seen.add(token)
        if not set(folders).issubset(seen):
            raise ValueError("Unattached folder.")
        # Iterative graph traversal avoids malicious cyclic/deep sidecars.
        visited = set()
        todo = [ROOT]
        while todo:
            parent = todo.pop()
            if parent in visited:
                raise ValueError("Folder cycle.")
            visited.add(parent)
            todo.extend(x for x in children[parent] if x in folders)
        if visited != {ROOT, *folders}:
            raise ValueError("Folder cycle or orphan tree.")
        sort_modes = value.get("sort_modes", {})
        if not isinstance(sort_modes, dict) or any(
            key not in children or mode not in ("manual", "name", "type", "size", "lock")
            for key, mode in sort_modes.items()
        ):
            raise ValueError("Invalid folder sort modes.")
        self.sort_modes = dict(sort_modes)
        self.folders = dict(folders)
        # Accept older mixed-order version-1 layouts without writing on load.
        # The saved baseline is initialized from this canonical in-memory tree.
        self.children = {parent: _folders_first(items, self.folders)
                         for parent, items in children.items()}
        if self.current not in self.children:
            self.current = ROOT

    @staticmethod
    def _valid_name(name: str) -> bool:
        return 0 < len(name.strip()) <= 120 and name == name.strip() and not any(ord(c) < 32 or c in "/\\" for c in name) and name not in {".", ".."}

    def _reconcile(self) -> None:
        valid = set(self.ids) | set(self.folders)
        seen = set()
        for parent, items in self.children.items():
            self.children[parent] = [x for x in items if x in valid]
            seen.update(self.children[parent])
        self.children[ROOT].extend(x for x in self.ids if x not in seen)
        self._normalize_order()

    def _normalize_order(self) -> None:
        for parent, items in self.children.items():
            self.children[parent] = _folders_first(items, self.folders)

    def category_tokens(self, parent: str, token: str) -> list[str]:
        """Manual peers of the same category, in their current order."""
        folder = token in self.folders
        return [item for item in self.children.get(parent, [])
                if (item in self.folders) == folder]

    def _check_writable(self) -> None:
        if self.error:
            raise TwistedMirrorError(self.error)
        try:
            if host_signature(self.host)!=self._fingerprint:
                raise TwistedMirrorError("HOST changed in another session. Reload the HOST before editing.")
            if self.imported_legacy:
                if not self.path.is_file() or self.path.is_symlink() or self.path.stat().st_size>MAX_LAYOUT_BYTES:
                    raise TwistedMirrorError("Legacy layout changed. Reload the HOST.")
                if hashlib.sha256(self.path.read_bytes()).hexdigest()!=self._legacy_fingerprint:
                    raise TwistedMirrorError("Legacy layout changed. Reload the HOST.")
        except OSError as exc:
            raise TwistedMirrorError(f"Unable to read TARGET layout: {exc}") from exc

    def _save(self, *, current_index=None):
        # Only a transient write lock; no separate persistent organization file.
        lock=self.host.with_name(self.host.name+".tm-write.lock")
        try:
            descriptor=os.open(lock,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        except FileExistsError as exc:
            raise TwistedMirrorError("Another instance is editing this HOST (or left a stale .tm-write.lock). Reload first.") from exc
        except OSError as exc:
            raise TwistedMirrorError(f"Unable to lock HOST: {exc}") from exc
        try:
            with os.fdopen(descriptor,"w",encoding="utf-8") as stream:
                stream.write(str(os.getpid()))
            self._check_writable()
            raw=json.dumps(self.snapshot(),ensure_ascii=False,separators=(",",":")).encode("utf-8")
            if len(raw)>MAX_LAYOUT_BYTES:
                raise TwistedMirrorError("TARGET layout exceeds the supported size.")
            kwargs = {"current_index": current_index} if current_index is not None else {}
            if self.require_full_save:
                kwargs["force_full"]=True
            index=replace_layout(self.host,raw,expected_signature=self._fingerprint,
                                 max_payload_bytes=self.max_payload_bytes,before_replace=self._check_writable,**kwargs)
            self._fingerprint=host_signature(self.host)
            self.last_index=index
            self._saved_snapshot=self.snapshot()
            self.saved_revision=self.revision
            self._dirty=False
            self.require_full_save=False
            self.retire_legacy()
            if self.on_saved is not None:
                self.on_saved(index)
            return index
        finally:
            try:
                lock.unlink(missing_ok=True)
            except OSError:
                self.legacy_cleanup_warning="Could not remove the transient .tm-write.lock. Close other instances before clearing the stale lock."

    def retire_legacy(self):
        if not self.imported_legacy:
            return
        try:
            if not self.path.is_symlink() and self.path.is_file() and self.path.stat().st_size<=MAX_LAYOUT_BYTES and hashlib.sha256(self.path.read_bytes()).hexdigest()==self._legacy_fingerprint:
                self.path.unlink()
            else:
                self.legacy_cleanup_warning="Legacy layout changed during migration; left it untouched."
        except OSError:
            self.legacy_cleanup_warning="Layout is embedded; the redundant legacy sidecar could not be removed."
        self.imported_legacy=False

    def working_copy(self):
        draft=copy.copy(self)
        for key in ("ids","folders","children","sort_modes","undo_stack","redo_stack","clipboard","_saved_snapshot"):
            setattr(draft,key,copy.deepcopy(getattr(self,key)))
        draft.on_saved=None
        draft.last_index=None
        return draft

    def migrate_legacy(self):
        if self.imported_legacy:
            return self._save()
        return None

    def _commit(self, change) -> None:
        before = self.snapshot()
        current = self.current
        if self.error:
            raise TwistedMirrorError(self.error)
        old_revision,old_dirty=self.revision,self._dirty
        try:
            change()
            # Normalize before comparing snapshots, so category-boundary
            # no-ops cannot create dirty revisions, undo entries or saves.
            self._normalize_order()
            if before == self.snapshot():
                return
            self._record_edit()
            if not self.deferred:
                self._save()
        except BaseException:
            self.revision,self._dirty=old_revision,old_dirty
            self._restore(before)
            self.current = current
            raise
        self.undo_stack.append(before)
        self.undo_stack = self.undo_stack[-100:]
        self.redo_stack.clear()

    def parent(self, token: str) -> str:
        return next((parent for parent, items in self.children.items() if token in items), ROOT)

    def ancestry(self, token: str) -> list[str]:
        values = []
        while token:
            values.append(token)
            token = self.parent(token)
        return [ROOT, *reversed(values)]

    def descendants(self, folder: str) -> list[str]:
        if folder not in self.children:
            return []
        values = []
        todo = list(reversed(self.children[folder]))
        while todo:
            token = todo.pop()
            if token in self.folders:
                todo.extend(reversed(self.children[token]))
            else:
                values.append(token)
        return values

    def _name(self, name: str, parent: str, ignore: str = "") -> str:
        name = name.strip()
        if not self._valid_name(name):
            raise TwistedMirrorError("Enter a folder name of 1–120 characters without slashes or control characters.")
        if any(self.folders.get(t, "").casefold() == name.casefold() for t in self.children[parent] if t != ignore):
            raise TwistedMirrorError("A folder with that name already exists here.")
        return name

    @property
    def sort_mode(self) -> str:
        return self.sort_modes.get(self.current, "manual")

    def set_sort_mode(self, mode: str) -> None:
        if mode not in ("manual", "name", "type", "size", "lock"):
            raise TwistedMirrorError("Unknown sort mode.")
        self._commit(lambda: self.sort_modes.__setitem__(self.current, mode))

    def top_items(self, tokens: Iterable[str]) -> list[str]:
        values = list(dict.fromkeys(tokens))
        selected = set(values)
        return [t for t in values if not (set(self.ancestry(self.parent(t))) & selected)]

    def paste_duplicates(self, tokens: Iterable[str], id_map: dict[str, str], destination: str) -> None:
        """Register newly written independent IDs and reproduce copied folder trees."""
        if destination not in self.children or any(t not in self.ids and t not in self.folders for t in tokens):
            raise TwistedMirrorError("Copied layout changed; reload the HOST.")
        # Snapshot source children to make copy-into-descendant finite.
        source = self.snapshot()
        roots = self.top_items(tokens)
        original_ids = list(self.ids)
        def change():
            self.ids.extend(id_map.values())
            pending = [(t, destination) for t in reversed(roots)]
            while pending:
                token, parent = pending.pop()
                if token not in source["folders"]:
                    self.children[parent].append(id_map[token])
                    continue
                name = source["folders"][token]
                used = {self.folders.get(t, "").casefold() for t in self.children[parent]}
                candidate = name
                n = 2
                while candidate.casefold() in used:
                    suffix = f" ({n})"
                    candidate = name[:120-len(suffix)] + suffix
                    n += 1
                new = FOLDER + uuid.uuid4().hex
                self.folders[new] = candidate
                self.children[new] = []
                self.children[parent].append(new)
                if token in source["sort_modes"]:
                    self.sort_modes[new] = source["sort_modes"][token]
                pending.extend((t, new) for t in reversed(source["children"][token]))
        try:
            self._commit(change)
        except BaseException:
            self.ids = original_ids
            raise
        # The HOST has changed. Layout undo must never undo payload duplication.
        if id_map:
            self.undo_stack.clear()
            self.redo_stack.clear()

    def create(self, name: str) -> str:
        token = FOLDER + uuid.uuid4().hex
        name = self._name(name, self.current)
        def change():
            self.folders[token] = name
            self.children[token] = []
            self.children[self.current].append(token)
        self._commit(change)
        return token

    def rename(self, token: str, name: str) -> None:
        if token not in self.folders:
            raise TwistedMirrorError("Folder no longer exists.")
        name = self._name(name, self.parent(token), token)
        self._commit(lambda: self.folders.__setitem__(token, name))

    def move(self, tokens: Iterable[str], destination: str, before: str = "") -> None:
        if destination not in self.children:
            raise TwistedMirrorError("Destination folder no longer exists.")
        requested = list(dict.fromkeys(tokens))
        known = set(self.ids) | set(self.folders)
        if not requested or any(t not in known for t in requested):
            raise TwistedMirrorError("Select items that exist in the current HOST.")
        # A selected ancestor already carries its children.
        selected = set(requested)
        requested = [t for t in requested if not (set(self.ancestry(self.parent(t))) & selected)]
        for t in requested:
            if t in self.folders and t in self.ancestry(destination):
                raise TwistedMirrorError("A folder cannot be moved into itself or a descendant.")
        existing_names = {self.folders[t].casefold() for t in self.children[destination] if t in self.folders and t not in requested}
        for t in requested:
            if t in self.folders:
                name = self.folders[t].casefold()
                if name in existing_names:
                    raise TwistedMirrorError("The destination already contains a folder with that name.")
                existing_names.add(name)
        # Resolve the gap in the original destination list before removing
        # any selected IDs. A selected anchor is still a valid gap; only
        # surviving preceding siblings count toward its insertion index.
        destination_items = self.children[destination]
        if before and before not in destination_items:
            raise TwistedMirrorError("Destination insertion point no longer exists.")
        gap = destination_items.index(before) if before else len(destination_items)
        moving = set(requested)
        pos = sum(t not in moving for t in destination_items[:gap])
        def change():
            for t in requested:
                self.children[self.parent(t)].remove(t)
            items = self.children[destination]
            items[pos:pos] = requested
            # _commit performs the stable category partition, clamping
            # a cross-category gap to the nearest legal category boundary.

        self._commit(change)

    def dissolve(self, token: str) -> None:
        if token not in self.folders:
            return
        parent = self.parent(token)
        children = list(self.children[token])
        names = {self.folders[t].casefold() for t in self.children[parent] if t in self.folders and t != token}
        if any(self.folders[t].casefold() in names for t in children if t in self.folders):
            raise TwistedMirrorError("Rename colliding child folders before dissolving this folder.")
        def change():
            items = self.children[parent]
            pos = items.index(token)
            # Promoted child folders occupy the dissolved folder's place;
            # promoted capsules join the end of the destination capsule group,
            # like other arrivals. Existing manual peer order stays intact.
            items[pos:pos + 1] = [t for t in children if t in self.folders]
            items.extend(t for t in children if t not in self.folders)
            del self.folders[token]
            del self.children[token]
            self.sort_modes.pop(token, None)
            if self.current == token:
                self.current = parent
        self._commit(change)

    def history(self, redo: bool = False) -> bool:
        source, dest = (self.redo_stack, self.undo_stack) if redo else (self.undo_stack, self.redo_stack)
        if not source:
            return False
        before = self.snapshot()
        current = self.current
        state = source[-1]
        old_revision,old_dirty=self.revision,self._dirty
        try:
            if self.error:
                raise TwistedMirrorError(self.error)
            self._restore(state)
            self._reconcile()
            self._record_edit()
            if not self.deferred:
                self._save()
        except BaseException:
            self.revision,self._dirty=old_revision,old_dirty
            self._restore(before)
            self.current = current
            raise
        source.pop()
        dest.append(before)
        return True

    def copy_to_new_host(self, host: Path, ids: Iterable[str], place: dict[str, str] | None = None):
        ids=list(ids)
        if not ids or self.error:
            return None  # clean HOST must be exactly the original bytes
        other=Organization(host,ids,max_payload_bytes=self.max_payload_bytes)
        if other.error:
            raise TwistedMirrorError(other.error)
        current=other.snapshot()
        has_embedded=raw_layout(other.host) is not None
        # A generated output already bearing a layout may have new/removed IDs.
        # Reconcile the caller's validated session snapshot, then compare to
        # actual stored JSON, not just the reconciled in-memory tree.
        other._restore(self.snapshot())
        other._reconcile()
        for token,destination in (place or {}).items():
            if token in other.ids and destination in other.children:
                other.children[other.parent(token)].remove(token)
                other.children[destination].append(token)
        if other.host!=self.host:
            other.imported_legacy=False  # never delete unrelated destination sidecar
        stored=raw_layout(other.host) if has_embedded else None
        if stored is not None:
            # The output may contain an older mixed-order layout. Compare
            # its actual stored IDs (never prune/reconcile here) after the
            # order-only normalization. Metadata Save As must not trigger a
            # second full HOST rewrite just for category interleaving.
            actual=json.loads(stored)
            actual["children"]={parent:_folders_first(items,actual["folders"])
                                for parent,items in actual["children"].items()}
            actual.setdefault("sort_modes",{})
            if actual==other.snapshot():
                return None
        if has_embedded or self.imported_legacy or self.folders or self.sort_modes or other.snapshot()!=current or place:
            return other._save()
        return None
