"""Automatic reveal is exact, parameter-driven, and privacy-aware."""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QCoreApplication, QUrl

from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images
from twisted_mirror.qt_controller import AppController
from twisted_mirror.settings import AppSettings, SettingsStore


def wait(app, predicate, timeout=12):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        app.processEvents()
        if predicate():
            return
        time.sleep(.005)
    raise AssertionError("timed out")


def make_host(tmp_path, passwords, **settings):
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController()
    c.saveSettings({"layout_save_mode":"manual","auto_reveal_unencrypted":False,
                    "master_sound_enabled":False,"audio_muted":True,
                    "audio_volume":0,"animation_style":"none",**settings})
    host=tmp_path/"host.png"; Image.new("RGB",(22,22),"navy").save(host)
    files=[]
    for i in range(len(passwords)):
        path=tmp_path/f"image{i}.png"
        Image.new("RGB",(12+i,10),(30*i%255,90,120)).save(path)
        files.append(path)
    bundle=tmp_path/"bundle.png"
    embed_images(host,files,bundle,BuildOptions("standard_text",65536),target_passwords=passwords)
    c.loadHost(QUrl.fromLocalFile(str(bundle)));wait(app,lambda:c.capsuleCount==len(files) and not c.operationActive)
    return app,c,files


def test_reveal_with_unlocks_setting_migration_and_false_persistence(tmp_path):
    store=SettingsStore(base_dir=tmp_path)
    assert AppSettings().reveal_with_unlocks is True
    assert AppSettings.from_mapping({"grid_reveal_interval_ms":875}).reveal_with_unlocks is True
    old=AppSettings.from_mapping({"grid_reveal_interval_ms":875})
    assert old.grid_reveal_interval_ms==875
    old.reveal_with_unlocks=False
    store.save(old); assert store.load().reveal_with_unlocks is False
    invalid=AppSettings.from_mapping({"reveal_with_unlocks":"false","grid_reveal_interval_ms":875})
    assert invalid.reveal_with_unlocks is False and invalid.grid_reveal_interval_ms==875


@pytest.mark.parametrize("gradual,focused,in_grid",[(True,True,True),(True,False,True),
                                                    (False,True,False),(False,False,True)])
def test_single_auto_unlock_respects_reveal_mode(tmp_path,gradual,focused,in_grid):
    app,c,files=make_host(tmp_path,["one"],gradual_reveal=gradual,focused_revealing=focused,
                         grid_reveal_interval_ms=50,focused_reveal_interval_ms=50)
    assert c.settings["reveal_with_unlocks"] is True
    events=[]; idle_gaps=[]
    c.revealItemPresented.connect(lambda index,effect,volume,grid:events.append((index,volume,grid)))
    def observe():
        if c.currentCapsuleUnlocked and not c.currentCapsuleRevealed:
            idle_gaps.append(not c.operationActive)
    c.stateChanged.connect(observe)
    c.unlockMatching("one")
    wait(app,lambda:c.currentCapsuleRevealed and not c.operationActive)
    assert events==[(0,.5 if in_grid else 1.0,in_grid)]
    assert c.targetGridVisible==in_grid
    assert not any(idle_gaps), "unlock to auto reveal must not expose an idle gap"
    assert Path(QUrl(c.targetSource).toLocalFile()).read_bytes()==files[0].read_bytes()
    assert c.selectedCapsuleCount==0
    c._layout_autosave_timer.stop()


@pytest.mark.parametrize("follow",[False,True])
def test_exact_newly_unlocked_shared_slot_reveals_follow_folders(tmp_path,follow):
    app,c,_=make_host(tmp_path,["same","same","other",None,"prior","same"],
                       gradual_reveal=True,follow_reveal_folders=follow,grid_reveal_interval_ms=40)
    ids=[cap.capsule_id for cap in c._capsules]
    # One protected hidden capsule was unlocked for an extraction-type action in
    # the past, and one plaintext has been explicitly revealed.
    c.unlockCapsule(4,"prior",False);wait(app,lambda:not c.operationActive)
    c.revealCapsuleAt(3);wait(app,lambda:not c.operationActive)
    c.showTargetGrid();c.createFolder("A");outer=next(iter(c._organization.folders))
    c.openFolder(outer);c.createFolder("B");inner=next(x for x in c._organization.folders if x!=outer)
    c._organization.move([ids[1]],inner);c._organization.move([ids[5]],outer)
    c._emit_target_state();c.openFolder("")
    c.clearCapsuleSelection();c.toggleTargetSelection(0);c.toggleTargetSelection(2)
    c.copyLayoutSelection(False)
    clipboard=c._organization.clipboard[0],list(c._organization.clipboard[1])
    events=[]
    c.revealItemPresented.connect(lambda i,e,v,g:events.append((i,v,g,c.currentFolderId)))
    c.unlockCapsule(0,"same")
    wait(app,lambda:not c.operationActive)
    assert set(c._revealed)=={ids[0],ids[1],ids[3],ids[5]}
    assert events==[(0,.5,True,""),(1,.5,True,inner if follow else ""),
                    (5,.5,True,outer if follow else "")]
    assert c.currentFolderId==(outer if follow else "")
    assert c.selectedCapsuleIds==[ids[2]]
    assert c._organization.clipboard==clipboard
    assert c._capsule_accessible(c._capsules[4]) and ids[4] not in c._revealed
    # Hiding an accessible capsule and resubmitting its old password is not
    # a new unlock event; an unrelated incorrect password has no effect.
    c.hideCapsule(0);events.clear()
    c.unlockMatching("same");wait(app,lambda:not c.operationActive)
    c.unlockMatching("wrong");wait(app,lambda:not c.operationActive)
    assert ids[0] not in c._revealed and not events
    assert not c._capsule_accessible(c._capsules[2])
    c._layout_autosave_timer.stop()


def test_explicit_reveal_works_with_auto_disabled_and_cluster_batch_paths(tmp_path):
    app,c,_=make_host(tmp_path,["shared","shared","other","third"],
                       reveal_with_unlocks=False,gradual_reveal=True,grid_reveal_interval_ms=25)
    ids=[cap.capsule_id for cap in c._capsules]
    c.unlockCapsule(0,"shared");wait(app,lambda:not c.operationActive)
    assert c.unlockedCapsuleCount==2 and not c._revealed
    c.lockCapsule(0)
    # Explicit compatibility Reveal still reveals exactly the requested file.
    c.revealCapsule(0,"shared");wait(app,lambda:not c.operationActive)
    assert set(c._revealed)=={ids[0]} and not c.targetGridVisible
    assert c._capsule_accessible(c._capsules[1])
    c.saveSettings({"reveal_with_unlocks":True})
    groups={row["index"]:row["capsule_id"] for row in c.passwordClusters}
    c.revealPasswordBatch({groups[2]:"wrong",groups[3]:"third"});wait(app,lambda:not c.operationActive)
    assert set(c._revealed)=={ids[0],ids[3]} and c.targetGridVisible
    c.unlockCluster(groups[2],"other");wait(app,lambda:not c.operationActive)
    assert set(c._revealed)=={ids[0],ids[2],ids[3]}
    c.lockCapsule(2);c.clearCapsuleSelection();c.toggleTargetSelection(2)
    c.unlockSelection("other");wait(app,lambda:not c.operationActive)
    assert ids[2] in c._revealed and not c.selectedCapsuleIds
    c._layout_autosave_timer.stop()


def test_extraction_suppression_and_cancellation_during_reveal(tmp_path,monkeypatch):
    app,c,_=make_host(tmp_path,["shared","shared","other"],gradual_reveal=True,
                       grid_reveal_interval_ms=1000)
    ids=[cap.capsule_id for cap in c._capsules]
    # Explicit auth intent: unlock only for a later extraction, even though
    # the option is on by default.
    c.unlockMatching("shared",False);wait(app,lambda:not c.operationActive)
    assert c.unlockedCapsuleCount==2 and not c._revealed
    c.lockCapsule(0)
    original=c._decode_to_cache
    entered=threading.Event();release=threading.Event();results=[]
    def after_decode(*args,**kwargs):
        result=original(*args,**kwargs);results.append(result);entered.set()
        assert release.wait(8)
        return result
    monkeypatch.setattr(c,"_decode_to_cache",after_decode)
    c.unlockMatching("shared")
    try:
        wait(app,lambda:c.revealProcessActive and entered.is_set())
        c.interruptRevealProcess()
        release.set();wait(app,lambda:not c._active_tasks)
        assert not c._revealed and c.unlockedCapsuleCount==2
        assert not results[0][0].exists()
        assert results[0][1] is None or not results[0][1].exists()
    finally:
        release.set()
        c._layout_autosave_timer.stop()


def test_cancel_before_first_queued_reveal_cannot_consume_new_queue(tmp_path):
    app,c,_=make_host(tmp_path,["shared","shared"],gradual_reveal=False,focused_revealing=False)
    ids=[cap.capsule_id for cap in c._capsules]
    events=[]; cancelled=[]
    c.revealItemPresented.connect(lambda i,e,v,g:events.append(i))
    def restart():
        if c.revealProcessActive and not c.busy and not cancelled:
            cancelled.append(True)
            c.interruptRevealProcess()
            c.revealCapsuleAt(1)
    c.stateChanged.connect(restart)
    c.unlockMatching("shared")
    wait(app,lambda:not c.operationActive)
    assert cancelled and events==[1] and set(c._revealed)=={ids[1]}
    c._layout_autosave_timer.stop()


def test_auto_unlock_focused_sequence_countdown_can_be_interrupted(tmp_path):
    app,c,_=make_host(tmp_path,["shared","shared","other"],gradual_reveal=False,
                       focused_revealing=True,focused_reveal_interval_ms=5000)
    ids=[cap.capsule_id for cap in c._capsules]
    events=[]
    c.revealItemPresented.connect(lambda i,e,v,g:events.append((i,v,g)))
    c.unlockMatching("shared")
    wait(app,lambda:c.revealProcessActive and c.revealCountdownRemainingMs>0)
    assert events==[(0,1.0,False)]
    assert not c.targetGridVisible and c.currentCapsuleId==ids[0]
    assert c._capsule_accessible(c._capsules[1]) and ids[1] not in c._revealed
    c.interruptFocusedReveal()
    wait(app,lambda:not c.operationActive)
    assert set(c._revealed)=={ids[0]} and events==[(0,1.0,False)]
    assert c.unlockedCapsuleCount==2
    c._layout_autosave_timer.stop()


def test_cancel_auth_before_result_has_no_unlock_or_auto_reveal(tmp_path,monkeypatch):
    app,c,_=make_host(tmp_path,["one"])
    original=c._authenticate_unlock
    entered=threading.Event(); release=threading.Event()
    def gated(*args,**kwargs):
        result=original(*args,**kwargs);entered.set()
        assert release.wait(8)
        return result
    monkeypatch.setattr(c,"_authenticate_unlock",gated)
    c.unlockMatching("one")
    try:
        wait(app,lambda:c.operationActive and entered.is_set())
        c.cancelOperation()
        release.set();wait(app,lambda:not c.operationActive)
        assert c.lockedCapsuleCount==1 and not c._slot_keys and not c._revealed
        assert not c.revealProcessActive
    finally:
        release.set()
        c._layout_autosave_timer.stop()


def test_legacy_authentication_uses_ephemeral_verification_then_normal_queue(tmp_path,monkeypatch):
    # Current encrypted writer always emits v3. Exercise the legacy controller
    # authentication branch via a synthetic no-slot inspection/decode seam,
    # leaving packet-format crypto validation to the existing capsule tests.
    import twisted_mirror.qt_controller as controller_module
    from twisted_mirror.capsule import inspect_target
    from twisted_mirror.models import DecodedCapsuleFile
    app,c,files=make_host(tmp_path,["legacy"],reveal_with_unlocks=False,
                         gradual_reveal=True,grid_reveal_interval_ms=20)
    cap=c._capsules[0]
    monkeypatch.setattr(controller_module,"password_slot_id",lambda manifest:None)
    decoded_paths=[]
    metadata=inspect_target(files[0],c._settings.max_target_bytes)
    def decode(host,output,*,password=None,**kwargs):
        assert password=="legacy"
        output=Path(output)
        output.write_bytes(files[0].read_bytes())
        decoded_paths.append(output)
        return DecodedCapsuleFile(output,metadata,cap.manifest)
    monkeypatch.setattr(controller_module,"decode_capsule_to_path",decode)
    c.unlockCapsule(0,"legacy")
    wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleUnlocked and not c.currentCapsuleRevealed
    assert len(decoded_paths)==1 and decoded_paths[0].parent.name.startswith("tm-auth-")
    assert not decoded_paths[0].exists()
    c.lockCapsule(0)
    c.saveSettings({"reveal_with_unlocks":True})
    events=[]
    c.revealItemPresented.connect(lambda i,e,v,g:events.append((i,v,g)))
    c.unlockCapsule(0,"legacy");wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleRevealed and events==[(0,.5,True)]
    assert len(decoded_paths)==3 and decoded_paths[1].parent.name.startswith("tm-auth-")
    assert not decoded_paths[1].exists()
    assert c._revealed[cap.capsule_id].read_bytes()==files[0].read_bytes()
    c._layout_autosave_timer.stop()
