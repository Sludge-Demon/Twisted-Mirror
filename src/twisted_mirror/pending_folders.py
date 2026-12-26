"""Session-only pending import tree and non-following directory traversal."""
from __future__ import annotations

import copy
import json
import os
import stat
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from .errors import OperationCancelledError, TargetValidationError, TwistedMirrorError
from .layout_storage import MAX_LAYOUT_BYTES
from .models import TargetMetadata
from .organization import ROOT, Organization
from .operations import sanitize_target_filename

PENDING_FOLDER = "pending-folder:"
MAX_IMPORT_NODES = 30_000
MAX_IMPORT_DEPTH = 256
MAX_REPORT_ITEMS = 30


def lexical_path(value) -> Path:
    return Path(os.path.abspath(os.path.expanduser(os.fspath(value))))


def unsafe_link(st) -> bool:
    # Path.is_junction is only available in Python 3.12+. Reparse points
    # include Windows junctions and symlinks, including dangling links.
    return stat.S_ISLNK(st.st_mode) or bool(
        getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    )


def checked_stat(path: Path):
    """Check all lexical ancestors before any resolve/open."""
    path = lexical_path(path)
    for ancestor in reversed(path.parents):
        st = ancestor.lstat()
        if unsafe_link(st) or not stat.S_ISDIR(st.st_mode):
            raise TargetValidationError("Symbolic link, junction, reparse point or unsafe parent directory.")
    st = path.lstat()
    if unsafe_link(st):
        raise TargetValidationError("Symbolic link, junction or reparse point.")
    if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
        raise TargetValidationError("Not a regular file or directory.")
    return st


@dataclass(frozen=True)
class FileStamp:
    device: int
    inode: int
    size: int
    mtime_ns: int

    @classmethod
    def from_stat(cls, st):
        if unsafe_link(st) or not stat.S_ISREG(st.st_mode):
            raise TargetValidationError("Not a regular non-linked source file.")
        return cls(st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)

    @classmethod
    def read(cls, path):
        return cls.from_stat(checked_stat(path))

    def verify(self, path):
        if self != self.read(path):
            raise TargetValidationError(f"Pending target changed; remove and add it again: {Path(path).name}")


@dataclass
class PendingTree:
    folders: dict[str, str] = field(default_factory=dict)
    children: dict[str, list[str]] = field(default_factory=lambda: {ROOT: []})
    directories: dict[Path, str] = field(default_factory=dict)
    stamps: dict[Path, FileStamp] = field(default_factory=dict)
    current: str = ROOT

    def clone(self):
        return copy.deepcopy(self)

    def normalize(self):
        for parent, items in self.children.items():
            self.children[parent] = [t for t in items if t in self.folders] + [t for t in items if t not in self.folders]

    def parent(self, token):
        return next((p for p, items in self.children.items() if token in items), ROOT)

    def ancestry(self, token):
        values = []
        while token:
            values.append(token)
            token = self.parent(token)
        return [ROOT, *reversed(values)]

    def descendants(self, folder):
        result = []
        todo = list(reversed(self.children.get(folder, [])))
        while todo:
            token = todo.pop()
            if token in self.folders:
                todo.extend(reversed(self.children[token]))
            else:
                result.append(Path(token))
        return result

    def direct_files(self, folder=None):
        return [Path(t) for t in self.children.get(self.current if folder is None else folder, []) if t not in self.folders]

    def unique_name(self, name, parent, ignore=""):
        # Keep valid, portable labels unchanged. Report any remapping upstream.
        candidate = sanitize_target_filename(name)[:120].strip(" .")
        if not Organization._valid_name(candidate):
            candidate = "Folder"
        used = {self.folders[t].casefold() for t in self.children[parent] if t in self.folders and t != ignore}
        base = candidate
        n = 2
        while candidate.casefold() in used:
            suffix = f" ({n})"
            candidate = base[:120-len(suffix)] + suffix
            n += 1
        return candidate

    def add_directory(self, path, parent, *, nested=False):
        token = self.directories.get(path)
        if token is not None:
            old_parent = self.parent(token)
            # If a previously imported top-level subtree is now discovered
            # within an enclosing root, preserve it and its assigned files.
            if nested and old_parent == ROOT and parent != ROOT:
                self.children[ROOT].remove(token)
                self.folders[token] = self.unique_name(path.name, parent)
                self.children[parent].append(token)
            return token
        token = PENDING_FOLDER + uuid.uuid4().hex
        self.directories[path] = token
        self.folders[token] = self.unique_name(path.name, parent)
        self.children[token] = []
        self.children[parent].append(token)
        return token

    def add_file(self, path, stamp, parent):
        token = str(path)
        if path in self.stamps:
            # Path equality is case-insensitive on Windows; use the existing
            # string token, not a differently-cased spelling of the same path.
            token=str(next(p for p in self.stamps if p==path))
            old_parent = self.parent(token)
            if old_parent == ROOT and parent != ROOT:
                self.children[ROOT].remove(token)
                self.children[parent].append(token)
            return False
        self.stamps[path] = stamp
        self.children[parent].append(token)
        return True

    def remove_files(self, paths):
        for path in paths:
            token = str(path)
            parent = self.parent(token)
            if token in self.children[parent]:
                self.children[parent].remove(token)
            self.stamps.pop(path, None)

    def remove_folders(self, tokens):
        removed = set()
        for token in tokens:
            if token not in self.folders:
                continue
            parent = self.parent(token)
            if token in self.children[parent]:
                self.children[parent].remove(token)
            todo = [token]
            while todo:
                item = todo.pop()
                if item in self.folders:
                    todo.extend(self.children.pop(item))
                    self.folders.pop(item)
                    removed.add(item)
                else:
                    self.stamps.pop(Path(item), None)
            if self.current in removed:
                self.current = parent
        self.directories = {p:t for p,t in self.directories.items() if t not in removed}
        return removed

    def embedded_snapshot(self, paths, new_ids, base=None):
        """Map exact pending file order to generated capsule UUIDs."""
        ids = dict(zip(map(str, paths), new_ids, strict=True))
        if set(ids) != {str(p) for p in self.stamps} or len(ids) != len(new_ids):
            raise TwistedMirrorError("Pending TARGET tree does not match the files being embedded.")
        value = copy.deepcopy(base) if base is not None else {
            "version": 1, "folders": {}, "children": {ROOT: []}, "sort_modes": {}
        }
        folders, children = value["folders"], value["children"]
        todo = [(t, ROOT) for t in reversed(self.children[ROOT])]
        while todo:
            token, parent = todo.pop()
            if token not in self.folders:
                children[parent].append(ids[token])
                continue
            new = "folder:" + token.removeprefix(PENDING_FOLDER)
            while new in folders:
                new = "folder:" + uuid.uuid4().hex
            used = {folders[t].casefold() for t in children[parent] if t in folders}
            name = self.folders[token]
            candidate = name
            n = 2
            while candidate.casefold() in used:
                suffix = f" ({n})"
                candidate = name[:120-len(suffix)] + suffix
                n += 1
            folders[new] = candidate
            children[new] = []
            children[parent].append(new)
            todo.extend((t, new) for t in reversed(self.children[token]))
        for parent, items in children.items():
            children[parent] = [t for t in items if t in folders] + [t for t in items if t not in folders]
        if len(json.dumps(value,ensure_ascii=False,separators=(",",":")).encode("utf-8")) > MAX_LAYOUT_BYTES:
            raise TwistedMirrorError("Combined TARGET folder layout exceeds the supported size.")
        return value


@dataclass
class ImportBatch:
    tree: PendingTree
    files: list[tuple[Path, TargetMetadata]]
    skipped: int = 0
    renamed: int = 0
    relocated: int = 0
    notes: list[str] = field(default_factory=list)
    first_folder: str = ""
    imported_folders: list[str] = field(default_factory=list)


def scan_import(tree, inputs, host, max_bytes, *, allow_generic=False, context=None, inspect=None):
    """Work on a copy; commit only after a bounded, cancellable scan."""
    from .media_files import inspect_target
    inspect = inspect or inspect_target
    batch = ImportBatch(tree.clone(), [])
    work = batch.tree
    visited_count = 0
    host_identity = None
    if host is not None:
        try:
            st = host.stat()
            host_identity = (st.st_dev, st.st_ino)
        except OSError:
            pass

    def note(path, reason, *, renamed=False, relocated=False):
        if relocated:
            batch.relocated += 1
        elif renamed:
            batch.renamed += 1
        else:
            batch.skipped += 1
        if len(batch.notes) < MAX_REPORT_ITEMS:
            batch.notes.append(f"{path}: {reason}")

    def check():
        nonlocal visited_count
        visited_count += 1
        if context:
            context.check_cancelled()
            if visited_count % 50 == 1:
                context.report("inspect", 0, 0, f"Scanning folders · {len(batch.files)} file(s) accepted")
        if visited_count > MAX_IMPORT_NODES or len(work.folders)+len(work.stamps)>MAX_IMPORT_NODES:
            raise TwistedMirrorError("Folder import exceeds the entry limit; choose smaller groups.")

    roots=[]
    for value in dict.fromkeys(map(lexical_path, inputs)):
        try:
            st=checked_stat(value)
            if stat.S_ISDIR(st.st_mode) and not value.name:
                raise TargetValidationError("Choose a folder rather than the filesystem root.")
            roots.append((value,st))
        except (OSError,TwistedMirrorError) as exc:
            note(value.name or str(value),str(exc))
    # A parent directory chosen in the same drop subsumes explicit children.
    dirs=[p for p,st in roots if stat.S_ISDIR(st.st_mode)]
    roots=[(p,st) for p,st in roots if not any(p!=d and p.is_relative_to(d) for d in dirs)]
    seen_dirs=set()
    for root, root_stat in roots:
        todo=[(root,ROOT,0)]
        while todo:
            path,parent,depth=todo.pop()
            check()
            label=str(path.relative_to(root.parent))
            try:
                st=checked_stat(path)
                if not path.is_relative_to(root):
                    raise TargetValidationError("Path leaves selected folder.")
                if stat.S_ISDIR(st.st_mode):
                    if depth>MAX_IMPORT_DEPTH:
                        raise TargetValidationError("Folder nesting exceeds the supported depth.")
                    identity=(st.st_dev,st.st_ino)
                    if st.st_ino and identity in seen_dirs:
                        note(label,"Repeated directory identity; skipped.")
                        continue
                    if st.st_ino:
                        seen_dirs.add(identity)
                    # Bound enumeration before sorting; never follow entry links.
                    entries=[]
                    with os.scandir(path) as iterator:
                        for entry in iterator:
                            if context:
                                context.check_cancelled()
                            if len(entries)+visited_count>MAX_IMPORT_NODES:
                                raise TwistedMirrorError("Folder import exceeds the entry limit; choose smaller groups.")
                            entries.append(Path(entry.path))
                    # Detect a directory replacement before processing the
                    # enumerated child paths; none of those paths are opened yet.
                    after=checked_stat(path)
                    if not stat.S_ISDIR(after.st_mode) or (after.st_dev,after.st_ino)!=identity:
                        raise TargetValidationError("Directory changed while scanning; skipped.")
                    old=work.directories.get(path)
                    previous_parent=work.parent(old) if old else None
                    previous_name=work.folders.get(old)
                    token=work.add_directory(path,parent,nested=depth>0)
                    if old and previous_parent!=work.parent(token):
                        note(label,"Previously staged folder moved under the newly imported parent; existing assignments kept.",relocated=True)
                    if depth==0:
                        if not batch.first_folder:
                            batch.first_folder=token
                        if token not in batch.imported_folders:
                            batch.imported_folders.append(token)
                    if work.folders[token]!=path.name and work.folders[token]!=previous_name:
                        note(label,f"Displayed as {work.folders[token]!r}.",renamed=True)
                    entries.sort(key=lambda p:(p.name.casefold(),p.name))
                    todo.extend((p,token,depth+1) for p in reversed(entries))
                    continue
                stamp=FileStamp.from_stat(st)
                if host_identity and (st.st_dev,st.st_ino)==host_identity and st.st_ino:
                    note(label,"Current HOST; skipped.")
                    continue
                if path in work.stamps:
                    existing=next(p for p in work.stamps if p==path)
                    previous_parent=work.parent(str(existing))
                    work.add_file(path,work.stamps[path],parent)
                    if previous_parent!=work.parent(str(existing)):
                        note(label,"Previously staged loose file moved into the imported folder; existing assignment kept.",relocated=True)
                    else:
                        note(label,"Already staged; not duplicated.")
                    continue
                try:
                    metadata=inspect(path,max_bytes,allow_generic=allow_generic)
                except (OSError,TwistedMirrorError,ValueError) as exc:
                    note(label,str(exc))
                    continue
                stamp.verify(path)
                work.add_file(path,stamp,parent)
                batch.files.append((path,metadata))
            except OperationCancelledError:
                raise
            except (OSError,TargetValidationError) as exc:
                note(label,str(exc))
    work.normalize()
    # Reserve actual serialized layout size with representative capsule UUIDs.
    if work.folders:
        paths=list(work.stamps)
        work.embedded_snapshot(paths,[str(uuid.uuid4()) for _ in paths])
    if context:
        context.check_cancelled()
    return batch
