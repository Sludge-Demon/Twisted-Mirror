"""Stable Focus ordering, folder-aware reveal queue, and viewport requests."""
from __future__ import annotations

import time

import pytest
from PIL import Image
from PySide6.QtCore import QCoreApplication, QUrl

from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images
from twisted_mirror.qt_controller import AppController


def wait(app, predicate, timeout=12):
    until=time.monotonic()+timeout
    while time.monotonic()<until:
        app.processEvents()
        if predicate():
            return
        time.sleep(.005)
    raise AssertionError("timed out")


def host_fixture(tmp_path, passwords=None):
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController()
    c.saveSettings({"layout_save_mode":"manual","auto_reveal_unencrypted":False,
                    "reveal_with_unlocks":False,"gradual_reveal":False,
                    "focused_revealing":True,"focused_reveal_interval_ms":20,
                    "master_sound_enabled":False,"audio_muted":True,
                    "audio_volume":0,"animation_style":"none"})
    host=tmp_path/"host.png";Image.new("RGB",(22,22),"navy").save(host)
    files=[]
    for i,name in enumerate(("zulu","alfa","medium","bravo","yankee","charlie")):
        path=tmp_path/f"{name}.png"
        Image.new("RGB",(10+i*7,15+i),(i*25,90,120)).save(path)
        files.append(path)
    bundle=tmp_path/"bundle.png"
    embed_images(host,files,bundle,BuildOptions("standard_text",65536),
                 target_passwords=passwords or ["shared"]*len(files))
    c.loadHost(QUrl.fromLocalFile(str(bundle)));wait(app,lambda:c.capsuleCount==len(files) and not c.operationActive)
    c.unlockMatching("shared");wait(app,lambda:not c.operationActive)
    return app,c,files,bundle


def select_id(c,cid):
    return next(i for i,cap in enumerate(c._capsules) if cap.capsule_id==cid)


@pytest.mark.parametrize("mode",["manual","name","type","size","lock"])
def test_focus_order_frozen_before_metadata_reveal(tmp_path,mode):
    app,c,_,_=host_fixture(tmp_path)
    c.setGridSort(mode)
    initial=c._visible_capsule_ids()
    assert c.revealedCapsuleCount==0 and len(initial)==6
    # The initial name/type/size/lock comparator sees only protected
    # placeholders; revealing the 3rd item must not move its Focus position.
    c.prepareContextTarget(select_id(c,initial[2]))
    c.revealCapsuleAt(select_id(c,initial[2]))
    wait(app,lambda:not c.operationActive)
    assert c.targetPosition=="3 / 6" and c.currentCapsuleId==initial[2]
    assert c._focus_navigation_ids()==initial
    assert c.revealedCapsuleCount==1, "ordering never pre-decodes other files"
    for action,expected in [(c.nextTarget,3),(c.previousTarget,2),
                            (c.firstTarget,0),(c.previousTarget,5),
                            (c.lastTarget,5),(c.nextTarget,0)]:
        action();wait(app,lambda:not c.operationActive)
        assert c.currentCapsuleId==initial[expected]
        assert c.targetPosition==f"{expected+1} / 6"
        assert c._focus_navigation_ids()==initial
    scope=c.gridScopeKey
    requests=[]
    c.gridViewportRequested.connect(lambda reason,token:requests.append((reason,token,c.targetGridVisible,c.gridScopeKey)))
    c.showTargetGrid()
    assert requests==[("focus-return",initial[0],True,scope)]
    fresh=c._visible_capsule_ids()
    c.focusTarget(select_id(c,fresh[2]))
    assert c._focus_navigation_ids()==fresh and c.targetPosition=="3 / 6"
    c._layout_autosave_timer.stop()


def test_manual_unlock_and_reveal_in_focus_retains_snapshot(tmp_path):
    app,c,_,_=host_fixture(tmp_path,["shared","shared","other","shared","shared","shared"])
    c.setGridSort("name")
    initial=c._visible_capsule_ids()
    locked_id=c._capsules[2].capsule_id
    pos=initial.index(locked_id)
    c.focusTarget(select_id(c,initial[(pos-1)%len(initial)]))
    c.nextTarget()
    wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleId==locked_id and not c.currentCapsuleUnlocked
    c.unlockCapsule(select_id(c,locked_id),"other")
    wait(app,lambda:not c.operationActive)
    assert not c.targetGridVisible and c.currentCapsuleUnlocked
    assert c.targetPosition==f"{pos+1} / 6"
    c.revealCapsuleAt(select_id(c,locked_id));wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleRevealed and c._focus_navigation_ids()==initial
    c.nextTarget();wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleId==initial[(pos+1)%6]
    c._layout_autosave_timer.stop()


def test_focused_batch_sorted_per_folder_and_selected_viewer(tmp_path):
    app,c,_,_=host_fixture(tmp_path)
    ids=[cap.capsule_id for cap in c._capsules]
    c.createFolder("B");c.createFolder("A")
    b,a=tuple(c._organization.folders)
    c._organization.move([ids[0],ids[3]],a)
    c._organization.move([ids[2],ids[5]],b)
    c._emit_target_state()
    c.setGridSort("name")
    c.openFolder(a);c.setGridSort("size");order_a=c._visible_capsule_ids()
    c.openFolder(b);c.setGridSort("type");order_b=c._visible_capsule_ids()
    c.openFolder("");order_root=c._visible_capsule_ids()
    expected=order_a+order_b+order_root
    assert len(set(expected))==6
    c._selected_capsule_ids=set(ids)
    c._emit_target_state()
    presented=[]
    c.revealItemPresented.connect(lambda index,effect,volume,grid:presented.append(
        (c._capsules[index].capsule_id,c.targetPosition,volume,grid)
    ))
    c.revealSelected();wait(app,lambda:not c.operationActive)
    assert [row[0] for row in presented]==expected
    for folder_order in (order_a,order_b,order_root):
        assert [row[1] for row in presented if row[0] in folder_order]==["1 / 2","2 / 2"]
    assert all(row[2:]==(1.0,False) for row in presented)
    assert set(c.selectedCapsuleIds)==set(ids)
    # A new selected viewer uses current (now decoded) sorting, but only
    # the originally selected image IDs, not inspection/manifest order.
    current_intended=set(ids)-{ids[1]}
    c._selected_capsule_ids=current_intended
    c.showTargetGrid()
    expected_now=c._ordered_capsules_for_focus([cap for cap in c._capsules if cap.capsule_id in current_intended])
    expected_ids=[cap.capsule_id for cap in expected_now]
    assert c.startSelectedViewer(select_id(c,expected_ids[0]))
    assert c._viewer_capsule_ids==expected_ids
    c.viewerNext();wait(app,lambda:not c.operationActive)
    assert c.currentCapsuleId==expected_ids[1]
    assert c.viewerPosition==c.targetPosition=="2 / 5"
    assert set(c.selectedCapsuleIds)==current_intended
    c._layout_autosave_timer.stop()


def test_focus_return_moves_actual_folder_and_interrupts_autoplay(tmp_path):
    app,c,_,_=host_fixture(tmp_path)
    ids=[cap.capsule_id for cap in c._capsules]
    c.createFolder("A");outer=next(iter(c._organization.folders))
    c.openFolder(outer);c.createFolder("B");inner=next(x for x in c._organization.folders if x!=outer)
    c._organization.move([ids[0],ids[1]],inner)
    c._emit_target_state();c.openFolder("")
    c.saveSettings({"focused_reveal_interval_ms":5000})
    c._selected_capsule_ids={ids[0],ids[1]};c._emit_target_state()
    selected=c.selectedCapsuleIds[:]
    c.revealSelected();wait(app,lambda:c.revealProcessActive and c.revealCountdownRemainingMs>0)
    assert c.currentCapsuleId==ids[0] and c.currentFolderId==""
    records=[]
    c.gridViewportRequested.connect(lambda reason,token:records.append(
        (reason,token,c.currentFolderId,c.targetGridVisible,c.gridScopeKey)
    ))
    c.showTargetGrid()
    assert c.targetGridVisible and not c.revealProcessActive and c.currentFolderId==inner
    assert c.selectedCapsuleIds==selected
    assert ids[1] not in c._revealed
    assert records==[("focus-return",ids[0],inner,True,c.gridScopeKey)]
    scope=c.gridScopeKey
    c.showTargetGrid();assert len(records)==1 and c.gridScopeKey==scope
    c.openFolder("")
    assert records[-1][:4]==("folder-up",outer,"",True)
    c.openFolder(outer);assert records[-1][:4]==("folder-enter","",outer,True)
    c.openFolder(inner);c.openParentFolder()
    assert records[-1][:4]==("folder-up",inner,outer,True)
    c._layout_autosave_timer.stop()


def test_grid_scope_pending_and_host_sessions(tmp_path):
    app,c,_,bundle=host_fixture(tmp_path)
    host_scope=c.gridScopeKey
    c.createFolder("Host folder")
    folder=next(iter(c._organization.folders))
    c.saveLayout();wait(app,lambda:not c.operationActive)
    assert c.gridScopeKey==host_scope, "layout save keeps the same scope"
    c.openFolder(folder);empty_scope=c.gridScopeKey
    assert empty_scope!=host_scope
    c.showTargetGrid()
    assert c.currentFolderId==folder and c.gridScopeKey==empty_scope

    root=tmp_path/"pending-root";child=root/"nested";child.mkdir(parents=True)
    file=child/"pending.png";Image.new("RGB",(16,16),"red").save(file)
    c.loadTargets([QUrl.fromLocalFile(str(root))]);wait(app,lambda:c.pendingTreeReady and not c.operationActive)
    pending_root=c.gridScopeKey;outer=next(t for t,name in c._pending_tree.folders.items() if name==root.name)
    inner=next(t for t,name in c._pending_tree.folders.items() if name==child.name)
    c.openFolder(inner);inner_scope=c.gridScopeKey
    assert inner_scope!=pending_root
    records=[]
    c.gridViewportRequested.connect(lambda reason,token:records.append((reason,token,c.currentFolderId,c.targetGridVisible)))
    c.openFolder("")
    assert records[-1]==("folder-up",outer,"",True)
    c.focusTarget(c._target_paths.index(file))
    c.showTargetGrid()
    assert records[-1]==("focus-return",str(file),inner,True)
    assert c.gridScopeKey==inner_scope
    c.clearAllTargets();c.loadTargets([QUrl.fromLocalFile(str(root))])
    wait(app,lambda:c.pendingTreeReady and not c.operationActive)
    assert c.gridScopeKey!=pending_root
    c.clearAllTargets();c.loadHost(QUrl.fromLocalFile(str(bundle)))
    wait(app,lambda:c.hasCapsule and not c.operationActive)
    assert c.gridScopeKey!=host_scope
    c._layout_autosave_timer.stop()
