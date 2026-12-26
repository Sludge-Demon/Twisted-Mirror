"""Actual QML Focus arrows retain the Grid's pre-reveal ordering."""
from __future__ import annotations

import sys
import time
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtTest import QTest

from twisted_mirror.context_guard import install_target_context_filter
from twisted_mirror.gui import configure_qt_style
from twisted_mirror.media_controller import MediaController
from twisted_mirror.metadata_controller import MetadataController
from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images
from twisted_mirror.qt_controller import AppController

configure_qt_style()
app = QGuiApplication([])
c = AppController()
c.saveSettings({"layout_save_mode": "manual", "auto_reveal_unencrypted": False,
                "reveal_with_unlocks": False, "gradual_reveal": False,
                "focused_revealing": True, "focused_reveal_interval_ms": 1800,
                "animation_style": "none", "master_sound_enabled": False,
                "audio_muted": True, "audio_volume": 0})
media, metadata = MediaController(), MetadataController()
engine = QQmlApplicationEngine()
for name, obj in (("controller", c), ("mediaController", media), ("metadataController", metadata)):
    engine.rootContext().setContextProperty(name, obj)
engine.load(QUrl.fromLocalFile(str(Path.cwd() / "src/twisted_mirror/qml/Main.qml")))
w, = engine.rootObjects()
context_filter = install_target_context_filter(app, w, c.contextGuard)


def wait(predicate=lambda: True, timeout=15):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        app.processEvents()
        if predicate():
            QTest.qWait(40)
            return
        QTest.qWait(10)
    raise AssertionError(f"timeout: {c.currentCapsuleId}, {c.targetPosition}, busy={c.operationActive}")


def visual(item):
    yield item
    for child in item.childItems():
        yield from visual(child)


def card_click(token):
    card = next(item for item in visual(w.contentItem()) if item.objectName() == "grid-card-" + token)
    p = card.mapToScene(QPointF(card.width()/2, card.height()/2))
    QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, QPoint(round(p.x()), round(p.y())))


def grid_order():
    return [r["itemId"] for r in c.targetModel._rows if r["sourceKind"]=="capsule"]


def arrive(expected, position, total):
    wait(lambda:not c.operationActive and c.currentCapsuleId==expected and c.currentCapsuleRevealed)
    assert c.targetPosition==f"{position} / {total}", (c.targetPosition, position, total)
    assert not c.targetGridVisible


temp = Path(sys.argv[1]); temp.mkdir(exist_ok=True)
host = temp/"host.png"; Image.new("RGB",(22,22),"navy").save(host)
files=[]
for i in range(6):
    # All real names sort after the common concealed placeholder. Mixed kinds
    # also move through the Type groups as they become known.
    p = temp/f"Zulu-{5-i}.png"
    if i == 3:
        p = temp/"Zulu-report.txt"; p.write_text("Protected report",encoding="utf-8")
    else:
        Image.new("RGB",(20+i,20), (i*30,100,150)).save(p)
    files.append(p)
bundle = temp/"bundle.png"
embed_images(host,files,bundle,BuildOptions("standard_text",65536),target_passwords=["same-test"]*len(files))
c.loadHost(QUrl.fromLocalFile(str(bundle))); wait(lambda:c.capsuleCount==6 and not c.operationActive)
c.unlockMatching("same-test"); wait(lambda: not c.operationActive)
assert c.unlockedCapsuleCount==6 and c.revealedCapsuleCount==0
w.requestActivate(); wait()
for mode in ("manual","name","type","size","lock"):
    c.hideAllCapsules(); c.showTargetGrid(); c.setGridSort(mode); wait()
    grid = next(item for item in visual(w.contentItem()) if item.objectName() == "targetGrid")
    grid.setProperty("contentY", grid.property("originY")); wait()
    first_order=grid_order()
    assert len(first_order)==6 and c.targetGridVisible
    assert all(r["name"]=="Encrypted target" for r in c.targetModel._rows), c.targetModel._rows
    # Select the second visible card before decoding so a resort would
    # immediately change its ordinal. Only the displayed sequence is expected.
    card_click(first_order[1]); arrive(first_order[1],2,6)
    if mode!="manual":
        assert grid_order()!=first_order, f"{mode}: fixture did not trigger a reorder"
    for position in (2,3,4,5,0,1):
        QTest.keyClick(w,Qt.Key_Right); arrive(first_order[position],position+1,6)
    for position in (0,5,4,3,2,1):
        QTest.keyClick(w,Qt.Key_Left); arrive(first_order[position],position+1,6)
    QTest.keyClick(w,Qt.Key_Home); arrive(first_order[0],1,6)
    QTest.keyClick(w,Qt.Key_End); arrive(first_order[-1],6,6)
    # Grid sorts by actual disclosed names now. A new Focus session uses
    # that updated sequence, not the previous frozen session.
    QTest.keyClick(w,Qt.Key_Escape); wait(lambda:c.targetGridVisible)
    latest=grid_order()
    row=c.gridRowForToken(latest[0])
    c.focusTarget(c.gridRowSnapshot(row)["itemIndex"]); arrive(latest[0],1,6)
    QTest.keyClick(w,Qt.Key_Right); arrive(latest[1],2,6)
    QTest.keyClick(w,Qt.Key_Escape); wait(lambda:c.targetGridVisible)
    print(f"{mode}: stable Focus navigation OK",flush=True)

# A focused sequence must not jump back into Focus after an explicit return.
c.hideAllCapsules(); c.showTargetGrid(); c.setGridSort("name"); c.selectAllCapsules()
initial=grid_order()
events=[]
c.revealItemPresented.connect(lambda index,effect,volume,grid: events.append(c._capsules[index].capsule_id))
c.revealSelected()
wait(lambda:c.revealCountdownRemainingMs>0 and len(events)==1)
assert events[0]==initial[0]
QTest.keyClick(w,Qt.Key_Escape); wait(lambda:c.targetGridVisible and not c.operationActive)
QTest.qWait(1900)
assert c.targetGridVisible and len(events)==1
print("GUI sorted Focus navigation OK",flush=True)
app.removeEventFilter(context_filter)
w.setVisible(False); w.deleteLater(); QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete); app.processEvents()
