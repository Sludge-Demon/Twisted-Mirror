"""Focus navigation is an exact, cancellable use of existing access."""
from __future__ import annotations

import threading
import time
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QCoreApplication, QUrl

from twisted_mirror.errors import TwistedMirrorError
from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images
from twisted_mirror.qt_controller import AppController


def wait(app, predicate, timeout=10):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        app.processEvents()
        if predicate():
            return
        time.sleep(.01)
    raise AssertionError("timed out")


def fixture(tmp_path):
    app = QCoreApplication.instance() or QCoreApplication([])
    c = AppController()
    c.saveSettings({"auto_reveal_unencrypted": False, "reveal_with_unlocks": False, "layout_save_mode": "manual",
                    "master_sound_enabled": False, "audio_muted": True, "audio_volume": 0})
    host = tmp_path / "host.png"
    Image.new("RGB",(22,22),"navy").save(host)
    files=[]
    for i in range(5):
        path=tmp_path/f"image{i}.png"
        Image.new("RGB",(12+i,10),"green").save(path)
        files.append(path)
    text=tmp_path/"text.txt"; text.write_text("Test payload.", encoding="utf-8"); files.append(text)
    bundle=tmp_path/"bundle.png"
    embed_images(host,files,bundle,BuildOptions("standard_text",65536),
                 target_passwords=[None,None,"locked-test","unlock-test",None,None])
    c.loadHost(QUrl.fromLocalFile(str(bundle)))
    wait(app,lambda:c.capsuleCount==6 and not c.operationActive)
    c.unlockCapsule(3,"unlock-test")
    wait(app,lambda:not c.operationActive)
    c.revealCapsuleAt(0)
    wait(app,lambda:not c.operationActive and c.revealedCapsuleCount==1)
    return app,c,files


def test_focus_navigation_access_selection_order_and_effect(tmp_path):
    app,c,files=fixture(tmp_path)
    ids=[one.capsule_id for one in c._capsules]
    keys=dict(c._slot_keys); passwords=dict(c._capsule_passwords); locked=set(c._locked_capsule_ids)
    effects=[]; sequences=[]
    c.revealItemPresented.connect(lambda index,effect,volume,grid: effects.append((index,volume,grid)))
    c.revealSequenceChanged.connect(lambda:sequences.append(True))
    c.createFolder("Folder")
    folder=next(iter(c._organization.folders))
    # Deliberately reorder the current folder's manual sequence.
    c._organization.move([ids[3]],"",ids[1]); c._emit_target_state()
    c._organization.move([ids[4]],folder); c._emit_target_state()
    c.clearCapsuleSelection(); c.toggleTargetSelection(0); c.toggleTargetSelection(1)
    c.focusTarget(0)
    selected=c.selectedCapsuleIds[:]
    c.nextTarget()
    wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleId==ids[3] and c.currentCapsuleRevealed
    assert Path(QUrl(c.targetSource).toLocalFile()).read_bytes()==files[3].read_bytes()
    assert c.selectedCapsuleIds==selected and c.currentFolderId==""
    assert effects==[(3,1.0,False)]
    c.nextTarget(); wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleId==ids[1] and c.currentCapsuleRevealed
    c.nextTarget(); wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleId==ids[2] and not c.currentCapsuleUnlocked
    assert not c.currentCapsuleRevealed and effects==[(3,1.0,False),(1,1.0,False)]
    c.nextTarget(); wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleId==ids[5] and c.currentTargetKind=="text"
    assert Path(QUrl(c.targetSource).toLocalFile()).read_bytes()==files[5].read_bytes()
    assert ids[4] not in c._revealed and c.currentFolderId==""
    c.nextTarget(); wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleId==ids[0], "wrap is within current folder"
    c.previousTarget(); wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleId==ids[5] and len(effects)==3
    assert not sequences, "manual focus navigation must not trigger pending context-open sequences"
    assert c._slot_keys==keys and c._capsule_passwords==passwords and c._locked_capsule_ids==locked

    # Legacy selected image snapshot retains its order, including a member
    # hidden after the snapshot was created.
    c.clearCapsuleSelection(); c.toggleTargetSelection(0); c.toggleTargetSelection(1)
    assert c.startSelectedViewer(0)
    c._hide_capsule(ids[1]); c._emit_target_state()
    c.viewerNext(); wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleId==ids[1] and c.currentCapsuleRevealed
    assert c.selectedCapsuleIds==[ids[0],ids[1]]
    assert effects[-1]==(1,1.0,False)
    c._layout_autosave_timer.stop()


def test_focus_navigation_cancels_even_completed_cache_before_delivery(tmp_path, monkeypatch):
    app,c,_=fixture(tmp_path)
    ids=[one.capsule_id for one in c._capsules]
    original=c._decode_to_cache
    entered=threading.Event(); release=threading.Event(); results=[]
    def after_decode(*args, **kwargs):
        result=original(*args,**kwargs)
        results.append(result)
        entered.set()
        assert release.wait(8)
        return result
    monkeypatch.setattr(c,"_decode_to_cache",after_decode)
    c.nextTarget()
    try:
        wait(app,lambda:c.focusNavigationPending and entered.is_set())
        assert c.busy and c.currentCapsuleId==ids[1] and not c.currentCapsuleRevealed
        c.nextTarget(); c.previousTarget()
        assert c.currentCapsuleId==ids[1] and len(results)==1
        c.showTargetGrid()
        assert c.targetGridVisible and not c.focusNavigationPending
        release.set()
        wait(app,lambda:not c.operationActive)
        assert c.targetGridVisible and ids[1] not in c._revealed
        assert not results[0][0].exists(), "cancelled private decoded cache must be removed"
        assert results[0][1] is None or not results[0][1].exists()
    finally:
        release.set()
        c._layout_autosave_timer.stop()


def test_focus_navigation_failure_and_clear_host(tmp_path, monkeypatch):
    app,c,_=fixture(tmp_path)
    ids=[one.capsule_id for one in c._capsules]
    original=c._decode_to_cache
    messages=[]
    c.messageRequested.connect(lambda title,message: messages.append((title,message)))
    def fail(*args,**kwargs):
        raise TwistedMirrorError("Controlled decode failure")
    monkeypatch.setattr(c,"_decode_to_cache",fail)
    c.nextTarget(); wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleId==ids[1] and not c.currentCapsuleRevealed
    assert c.currentCapsuleUnlocked and not c.focusNavigationPending
    assert messages and "Controlled decode failure" in messages[-1][1]
    assert not c.targetSource and not c.targetGridVisible

    # A host clear can invalidate a worker even after decode returned data.
    entered=threading.Event(); release=threading.Event(); results=[]
    def gated(*args,**kwargs):
        result=original(*args,**kwargs)
        results.append(result); entered.set()
        assert release.wait(8)
        return result
    monkeypatch.setattr(c,"_decode_to_cache",gated)
    c.focusTarget(0); c.nextTarget()
    try:
        wait(app,lambda:c.focusNavigationPending and entered.is_set())
        c.clearHost()
        assert not c.hasHost and not c.focusNavigationPending
        release.set()
        wait(app,lambda:not c._active_tasks)
        assert not c.hasCapsule and not c._revealed
        assert not results[0][0].exists()
    finally:
        release.set()
        c._layout_autosave_timer.stop()
