import os
import uuid
import json
import subprocess

import pytest
from PIL import Image

from twisted_mirror.pending_folders import (
    PendingTree, scan_import, unsafe_link
)
from twisted_mirror.errors import TwistedMirrorError, OperationCancelledError
from twisted_mirror.operation_context import OperationContext
from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images, remove_capsules
from twisted_mirror.layout_storage import parse_layout
from twisted_mirror.capsule import decode_capsule


def make_folder(tmp_path):
    root=tmp_path/"Adventure"
    for relative in ("Chapter A","Chapter B/Nested","Empty"):
        (root/relative).mkdir(parents=True)
    (root/"Chapter A"/"same.txt").write_text("first")
    (root/"Chapter B"/"same.txt").write_text("second")
    (root/"Chapter B/Nested"/"other.txt").write_text("nested")
    (root/"loose.txt").write_text("root")
    return root


def test_scan_recursive_tree_identity_order_and_overlap(tmp_path):
    root=make_folder(tmp_path)
    (root/"Chapter B"/"ignored.xyz").write_bytes(b"generic")
    host=root/"host.png";Image.new("RGB",(16,16),"red").save(host)
    loose=root/"loose.txt"
    first=scan_import(PendingTree(),[loose],host,10_000)
    assert first.files[0][0]==loose
    batch=scan_import(first.tree,[root,root/"Chapter B"],host,10_000)
    tree=batch.tree
    assert len(batch.files)==3
    assert batch.skipped==2 and batch.relocated==1
    assert len(tree.stamps)==4
    token=tree.directories[root]
    assert tree.children[""]==[token]
    assert [tree.folders[t] for t in tree.children[token] if t in tree.folders]==["Chapter A","Chapter B","Empty"]
    assert tree.children[tree.directories[root/"Empty"]]==[]
    assert tree.parent(str(loose))==token
    paths=list(tree.stamps);ids=[str(uuid.uuid4()) for _ in paths]
    snapshot=tree.embedded_snapshot(paths,ids)
    assert str(tmp_path) not in json.dumps(snapshot)
    for path,cid in zip(paths,ids,strict=True):
        parent=next(t for t,items in snapshot["children"].items() if cid in items)
        assert snapshot["folders"][parent]==path.parent.name
    # Reimport same root adds only new files, not a second hierarchy.
    (root/"new.txt").write_text("new")
    retry=scan_import(tree,[root],host,10_000)
    assert [p.name for p,_ in retry.files]==["new.txt"]
    assert retry.tree.children[""]==[token]


def _make_directory_redirect(link, target, junction_target):
    """Use a real directory symlink, or a real NTFS junction on Windows."""
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as symlink_error:
        if os.name != "nt":
            pytest.skip(f"Symlink creation unavailable: {symlink_error}")
        # Like the extraction escape regression, the cmd arguments are fixed,
        # temp-relative fixture names: no user-supplied path enters cmd parsing.
        try:
            result = subprocess.run(
                ["cmd.exe", "/d", "/c", "mklink", "/J", link.name, junction_target],
                cwd=link.parent, capture_output=True, timeout=15, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as junction_error:
            pytest.skip(
                f"Symlink creation unavailable: {symlink_error}; "
                f"Windows junction creation unavailable: {junction_error}"
            )
        if result.returncode:
            detail = (result.stdout + result.stderr).decode(errors="replace").strip()
            pytest.skip(
                f"Symlink creation unavailable: {symlink_error}; "
                f"Windows junction creation unavailable ({result.returncode}): {detail}"
            )
    # A successful command is not proof of a link. Check the filesystem's
    # actual redirect and reparse/link attributes before invoking the scanner.
    assert link.resolve(strict=True) == target.resolve(strict=True)
    assert unsafe_link(link.lstat())
    if not link.is_symlink():
        assert os.name == "nt"
        if hasattr(link, "is_junction"):
            assert link.is_junction()


def test_scan_skips_symlink_reparse_special_and_host_alias(tmp_path):
    root = make_folder(tmp_path.resolve())
    outside = root.parent / "outside"
    outside.mkdir()
    sentinel = outside / "secret.txt"
    sentinel.write_bytes(b"outside")
    escape = root / "linked-dir"
    loop = root / "linked-loop"
    file_link = root / "linked-file.txt"
    host = root.parent / "host.png"
    Image.new("RGB", (16, 16), "red").save(host)
    host_alias = root / "host-alias.png"
    pipe = root / "pipe.txt"
    try:
        _make_directory_redirect(escape, outside, r"..\outside")
        _make_directory_redirect(loop, root, r"..\Adventure")
        assert not escape.resolve(strict=True).is_relative_to(root)
        assert loop.resolve(strict=True) == root
        # A file symlink is an independent optional case on Windows: no NTFS
        # directory junction can stand in for one. Losing file-symlink privilege
        # must not suppress the real directory escape and cycle regressions.
        try:
            file_link.symlink_to(sentinel)
        except OSError:
            if os.name != "nt":
                raise
        if os.path.lexists(file_link):
            assert file_link.is_symlink()
            assert file_link.resolve(strict=True) == sentinel
            assert unsafe_link(file_link.lstat())

        try:
            os.link(host, host_alias)
        except OSError:
            pass
        if hasattr(os, "mkfifo"):
            os.mkfifo(pipe)

        from twisted_mirror.media_files import inspect_target
        inspected = []
        def record_inspection(path, *args, **kwargs):
            inspected.append(path)
            return inspect_target(path, *args, **kwargs)

        batch = scan_import(PendingTree(), [root], host, 10_000, inspect=record_inspection)
        expected = {root / "Chapter A/same.txt", root / "Chapter B/same.txt",
                    root / "Chapter B/Nested/other.txt", root / "loose.txt"}
        assert {p for p, _ in batch.files} == expected
        assert set(batch.tree.stamps) == expected
        assert set(inspected) == expected and len(inspected) == len(expected)
        assert set(batch.tree.directories) == {
            root, root / "Chapter A", root / "Chapter B",
            root / "Chapter B/Nested", root / "Empty",
        }
        refused = [escape, loop] + [p for p in (file_link, host_alias, pipe) if os.path.lexists(p)]
        assert batch.skipped == len(refused)
        for link in (escape, loop):
            assert any(link.name in note and "junction or reparse point" in note for note in batch.notes)
        if os.path.lexists(file_link):
            assert any(file_link.name in note and "junction or reparse point" in note for note in batch.notes)
        if os.path.lexists(host_alias):
            assert any(host_alias.name in note and "Current HOST" in note for note in batch.notes)
        if os.path.lexists(pipe):
            assert any(pipe.name in note and "Not a regular file or directory" in note for note in batch.notes)

        # Both selected redirects and explicitly selected children under those
        # redirects must be rejected before the scanner inspects any payload.
        inspected.clear()
        explicit = scan_import(PendingTree(), [escape, escape / sentinel.name, loop, loop / "loose.txt"],
                               host, 10_000, inspect=record_inspection)
        assert explicit.skipped == 4 and len(explicit.notes) == 4
        assert all("junction" in note and "reparse point" in note for note in explicit.notes)
        assert not explicit.files and not explicit.tree.stamps and not explicit.tree.directories
        assert not inspected
        assert unsafe_link(type("S", (), {"st_mode": 0o040000, "st_file_attributes": 0x400})())
    finally:
        # Never recursively remove a redirected folder. Delete just the link
        # itself even if the second creation or any later assertion failed.
        for link in (file_link, loop, escape):
            if link.is_symlink():
                link.unlink()
            elif os.name == "nt" and os.path.lexists(link):
                link.rmdir()
    assert all(not os.path.lexists(link) for link in (file_link, loop, escape))
    assert list(outside.iterdir()) == [sentinel] and sentinel.read_bytes() == b"outside"
    assert (root / "loose.txt").read_text() == "root"


def test_scan_empty_generic_collision_and_cancel(tmp_path):
    one=tmp_path/"one"/"Folder";two=tmp_path/"two"/"folder"
    one.mkdir(parents=True);two.mkdir(parents=True)
    (one/"empty").mkdir();(two/"unknown.bin").write_bytes(b"arbitrary")
    batch=scan_import(PendingTree(),[one,two],None,1024)
    assert not batch.files and batch.skipped==1
    assert sorted(batch.tree.folders[t] for t in batch.tree.children[""])==["Folder","folder (2)"]
    generic=scan_import(batch.tree,[two],None,1024,allow_generic=True)
    assert len(generic.files)==1 and generic.files[0][1].kind=="generic"
    context=OperationContext();context.cancel()
    with pytest.raises(OperationCancelledError):
        scan_import(PendingTree(),[one],None,1024,context=context)


@pytest.mark.parametrize("append",[False,True])
def test_folder_layout_single_embed_transaction(tmp_path,append,monkeypatch):
    root=make_folder(tmp_path)
    base=tmp_path/"base.png";Image.new("RGB",(16,16),"red").save(base)
    previous=tmp_path/"previous.txt";previous.write_text("existing")
    host=tmp_path/"old.png"
    def old_layout(old,new):
        return {"version":1,"folders":{"folder:old":"Adventure"},"children":{"":["folder:old"],"folder:old":new},"sort_modes":{}}
    old_ids=embed_images(base,[previous],host,BuildOptions("private_text",65536),layout_transform=old_layout).details["capsule_ids"]
    assert parse_layout(host)["folders"]=={"folder:old":"Adventure"}
    batch=scan_import(PendingTree(),[root],host,10_000)
    targets=[p for p,_ in batch.files]
    expected=[(m,batch.tree.stamps[p]) for p,m in batch.files]
    output=tmp_path/"output.png"
    def transform(old,new):
        assert old==(old_ids if append else [])
        return batch.tree.embedded_snapshot(targets,new,parse_layout(host) if append else None)
    from twisted_mirror import layout_storage
    def forbidden(*args,**kwargs):pytest.fail("standalone layout write")
    monkeypatch.setattr(layout_storage,"replace_layout",forbidden)
    result=embed_images(host,targets,output,BuildOptions("private_text",65536),append_existing=append,
                        layout_transform=transform,expected_sources=expected,target_passwords=["pw",None,None,None])
    snapshot=parse_layout(output)
    root_names=[snapshot["folders"][t] for t in snapshot["children"][""]]
    assert root_names==(["Adventure","Adventure (2)"] if append else ["Adventure"])
    for path,cid in zip(targets,result.details["capsule_ids"],strict=True):
        assert decode_capsule(output,max_target_bytes=10000,capsule_id=cid,password="pw" if path==targets[0] else None).data==path.read_bytes()
    clean=tmp_path/"clean.png";remove_capsules(output,clean)
    assert clean.read_bytes()==base.read_bytes()
    assert parse_layout(host)["folders"]=={"folder:old":"Adventure"}


def test_changed_import_fails_before_output_and_strict_mapping(tmp_path):
    root=make_folder(tmp_path)
    host=tmp_path/"host.png";Image.new("RGB",(16,16),"blue").save(host)
    batch=scan_import(PendingTree(),[root],host,10_000)
    paths=[p for p,_ in batch.files];expected=[(m,batch.tree.stamps[p]) for p,m in batch.files]
    output=tmp_path/"out.png";before=host.read_bytes()
    paths[0].write_text("changed")
    with pytest.raises(TwistedMirrorError,match="changed"):
        embed_images(host,paths,output,BuildOptions("private_text",65536),expected_sources=expected)
    assert not output.exists() and host.read_bytes()==before
    with pytest.raises(TwistedMirrorError,match="exactly once"):
        embed_images(host,paths,output,BuildOptions("private_text",65536),layout_transform=lambda old,new:{
            "version":1,"folders":{},"children":{"":new[:-1]}})
    assert not output.exists() and host.read_bytes()==before


def wait_controller(app,predicate,timeout=12):
    import time
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        app.processEvents()
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError("Controller operation timed out.")


def test_controller_folder_import_selection_passwords_embed_and_extract(tmp_path,monkeypatch):
    from PySide6.QtCore import QCoreApplication,QUrl
    from twisted_mirror.qt_controller import AppController
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"layout_save_mode":"manual","auto_reveal_unencrypted":False})
    root=make_folder(tmp_path)
    c.loadTargetFolder(QUrl.fromLocalFile(str(root)))
    wait_controller(app,lambda:not c.busy and c.targetCount==4)
    assert c.pendingTreeReady and c.hasPendingFolders and c.targetGridVisible
    assert len(c._target_model._rows)==1 and c._target_model._rows[0]["sourceKind"]=="folder"
    assert c.targetIndex==-1 and c.pendingFolderSelected and c.selectedPendingTargetCount==4
    token=c._pending_tree.directories[root]
    c.assignTargetPassword(-1,"outer","outer","selection")
    assert c._target_passwords==["outer"]*4
    c.openFolder(token)
    visible=[row["name"] for row in c._target_model._rows]
    assert visible==["Chapter A","Chapter B","Empty","loose.txt"]
    assert c.hasCurrentPendingTarget and c.targetIndex==c._target_paths.index(root/"loose.txt")
    nested=c._pending_tree.directories[root/"Chapter B"]
    c.openFolder(nested)
    assert [row["name"] for row in c._target_model._rows]==["Nested","same.txt"]
    c.selectAllCapsules()
    assert c.selectedPendingTargetCount==2
    c.assignTargetPassword(c.targetIndex,"inner","inner","selection")
    for p,pw in zip(c._target_paths,c._target_passwords,strict=True):
        assert pw==("inner" if p.is_relative_to(root/"Chapter B") else "outer")
    c.openParentFolder()
    c.clearTarget()
    assert (root/"loose.txt").exists() and c.targetCount==3
    c.openParentFolder()
    base=tmp_path/"base.png";Image.new("RGB",(16,16),"red").save(base)
    c.loadHost(QUrl.fromLocalFile(str(base)))
    wait_controller(app,lambda:not c.busy and c.hasHost)
    assert c.pendingTreeReady and c.targetCount==3
    output=tmp_path/"out.png";c.embed(QUrl.fromLocalFile(str(output)),"","",False)
    wait_controller(app,lambda:not c.busy and c.capsuleCount==3)
    assert not c.hasPendingFolders and not c.hasTarget and c.targetGridVisible
    snapshot=parse_layout(output)
    root_token=snapshot["children"][""][0]
    assert snapshot["folders"][root_token]=="Adventure"
    assert {snapshot["folders"][t] for t in snapshot["children"][root_token]}=={"Chapter A","Chapter B","Empty"}
    assert c.lockedCapsuleCount==0
    extracted=tmp_path/"extracted";extracted.mkdir()
    c.extractAllToFolder(QUrl.fromLocalFile(str(extracted)))
    wait_controller(app,lambda:not c.busy)
    for relative,text in [("Chapter A/same.txt","first"),("Chapter B/same.txt","second"),("Chapter B/Nested/other.txt","nested")]:
        assert (extracted/"Adventure"/relative).read_text()==text
    assert (extracted/"Adventure"/"Empty").is_dir()
    assert not (extracted/"Adventure"/"loose.txt").exists()


def test_controller_empty_folder_and_removal_do_not_modify_source(tmp_path,monkeypatch):
    from PySide6.QtCore import QCoreApplication,QUrl
    from twisted_mirror.qt_controller import AppController
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"layout_save_mode":"manual"})
    root=tmp_path/"Empty";(root/"Sub").mkdir(parents=True)
    c.loadTargetFolder(QUrl.fromLocalFile(str(root)))
    wait_controller(app,lambda:not c.busy and c.pendingTreeReady)
    assert c.pendingEntryCount==2 and c.targetGridVisible and not c.hasTarget and not c.hasCurrentPendingTarget
    token=c._pending_tree.directories[root]
    c.removePendingFolder(token)
    assert not c.pendingTreeReady and not c.hasTarget and (root/"Sub").is_dir()
    c.loadTargetFolder(QUrl.fromLocalFile(str(root)))
    wait_controller(app,lambda:not c.busy and c.pendingTreeReady)
    c.clearAllTargets()
    assert c.pendingEntryCount==0 and not c.hasPendingFolders and (root/"Sub").is_dir()


def test_controller_append_folder_and_preserve_dirty_existing_layout(tmp_path,monkeypatch):
    from PySide6.QtCore import QCoreApplication,QUrl
    from twisted_mirror.qt_controller import AppController
    from twisted_mirror import organization
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"layout_save_mode":"manual","auto_reveal_unencrypted":False})
    base=tmp_path/"base.png";Image.new("RGB",(16,16),"red").save(base)
    old=tmp_path/"old.txt";old.write_text("existing")
    host=tmp_path/"old.png"
    old_id=embed_images(base,[old],host,BuildOptions("private_text",65536)).details["capsule_ids"][0]
    c.loadHost(QUrl.fromLocalFile(str(host)));wait_controller(app,lambda:not c.busy and c.capsuleCount==1)
    c.createFolder("Adventure")
    org=c._organization;folder=next(iter(org.folders))
    org.move([old_id],folder);org.current=folder;org.set_sort_mode("name")
    assert c.layoutDirty
    root=make_folder(tmp_path)
    c.loadTargetFolder(QUrl.fromLocalFile(str(root)))
    wait_controller(app,lambda:not c.busy and c.pendingTreeReady)
    def forbidden(*args,**kwargs):pytest.fail("redundant standalone layout write")
    monkeypatch.setattr(organization,"replace_layout",forbidden)
    before=host.read_bytes();output=tmp_path/"appended.png"
    c.embed(QUrl.fromLocalFile(str(output)),"","",True)
    wait_controller(app,lambda:not c.busy and c.capsuleCount==5)
    assert host.read_bytes()==before
    saved=parse_layout(output)
    assert saved["children"][folder]==[old_id] and saved["sort_modes"][folder]=="name"
    assert [saved["folders"][t] for t in saved["children"][""]]==["Adventure","Adventure (2)"]
    assert not c.layoutDirty and not c.hasPendingFolders
