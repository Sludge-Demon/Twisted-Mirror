"""Actual QML pointer ownership under long TARGET Grid wheel scrolling."""
import sys
import time
import wave
from pathlib import Path

from PIL import Image
from pypdf import PdfWriter
from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QWheelEvent
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtTest import QTest
from shiboken6 import isValid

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
c.saveSettings({"layout_save_mode": "manual", "gradual_reveal": False,
                "animation_style": "none", "master_sound_enabled": False,
                "audio_muted": True, "audio_volume": 0})
media, metadata = MediaController(), MetadataController()
engine = QQmlApplicationEngine()
for name, obj in (("controller", c), ("mediaController", media), ("metadataController", metadata)):
    engine.rootContext().setContextProperty(name, obj)
engine.load(QUrl.fromLocalFile(str(Path.cwd() / "src/twisted_mirror/qml/Main.qml")))
w, = engine.rootObjects()
context_filter = install_target_context_filter(app, w, c.contextGuard)


def wait_until(predicate=lambda: True, seconds=12, pause=35):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            QTest.qWait(pause)
            return
        QTest.qWait(20)
    raise AssertionError("timed out")


def visual(item):
    yield item
    for child in item.childItems():
        yield from visual(child)


def find(name):
    return next((i for i in visual(w.contentItem()) if i.objectName() == name), None)


def item(name):
    value = find(name)
    assert value is not None, name
    return value


def pos(ob, x=None, y=None):
    point = ob.mapToScene(QPointF(ob.width()/2 if x is None else x, ob.height()/2 if y is None else y))
    return QPoint(round(point.x()), round(point.y()))


def wheel(point, delta=-120, pixels=0, held=True):
    event = QWheelEvent(QPointF(point), QPointF(w.mapToGlobal(point)),
                        QPoint(0, pixels), QPoint(0, delta),
                        Qt.LeftButton if held else Qt.NoButton,
                        Qt.NoModifier, Qt.ScrollUpdate, False)
    QCoreApplication.sendEvent(w, event)
    QTest.qWait(22)


def gesture_point():
    return pos(grid, min(270, grid.width()-40), min(85,grid.height()-40))


def scroll_end(point, down=True, held=True):
    for _ in range(100):
        wheel(point, -120 if down else 120, held=held)
        y = grid.property("contentY")
        limit = grid.property("originY") + max(0,grid.property("contentHeight")-grid.height()) if down else grid.property("originY")
        if abs(y-limit)<1:
            return
    raise AssertionError("wheel did not reach bound")


def current_marker():
    return next((i.objectName() for i in visual(grid) if i.objectName().startswith("reorder-marker-") and i.isVisible()), None)


def start_drag(token):
    source = item("grid-card-"+token)
    point = pos(source)
    QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, point)
    for n in range(1,5):
        QTest.mouseMove(w, point+QPoint(n*7,n*6), 15)
    target=point+QPoint(28,24)
    wait_until(lambda: ghost.isVisible())
    assert w.mouseGrabberItem() is stable
    return source,target


def show_top():
    grid.setProperty("contentY", grid.property("originY"))
    wait_until()


def row_tokens():
    return [row["itemId"] for row in c._target_model._rows]


temp=Path(sys.argv[1]); temp.mkdir(exist_ok=True)
host=temp/"host.png"; Image.new("RGB",(22,22),"navy").save(host)
files=[]
for i in range(84):
    ext=("png","jpg","webp","gif","txt","pdf","wav")[i%7]
    path=temp/f"target{i:02}.{ext}"
    if ext in ("png","jpg","webp","gif"):
        Image.new("RGB",(30+(i%17)*3,40+(i%13)*5),(i*7%256,i*17%256,i*31%256)).save(path)
    elif ext=="txt":
        path.write_text("Test payload\n"*(i+1), encoding="utf-8")
    elif ext=="pdf":
        doc=PdfWriter(); doc.add_blank_page(width=40+i,height=100+i); doc.write(str(path))
    else:
        with wave.open(str(path),"wb") as audio:
            audio.setnchannels(1); audio.setsampwidth(2); audio.setframerate(8000)
            audio.writeframes(b"\0\0"*(1000+i))
    files.append(path)
bundle=temp/"bundle.png"
embed_images(host,files,bundle,BuildOptions("standard_text",65536),
             target_passwords=["drag-test" if i%7==1 else None for i in range(84)])
c.loadHost(QUrl.fromLocalFile(str(bundle))); wait_until(lambda:c.capsuleCount==84 and not c.busy)
ids=[o.capsule_id for o in c._capsules]
c.showTargetGrid(); c.createFolder("A folder"); c.createFolder("B folder")
wait_until()
folder_a,folder_b=tuple(c._organization.folders)
grid=item("targetGrid"); stable=item("targetStableGridGesture"); ghost=item("organizationDragGhost")
assert grid.property("count")==86

# Checked pair; start near top and hold left while the wheel destroys the
# original delegate. Keep pointer stationary: hit marker must change anyway.
c.clearCapsuleSelection(); c.toggleTargetSelection(1); c.toggleTargetSelection(2)
wait_until()
selected=c.selectedCapsuleIds[:]; source,target=start_drag(ids[1])
before=c._organization.snapshot(); revision=c._organization.revision
marker=current_marker()
wheel(target)
wheel(target)
assert ghost.isVisible() and current_marker()!=marker
scroll_end(target)
assert not isValid(source), "test must exceed delegate virtualization cache"
assert ghost.isVisible() and stable.property("pressed") and w.mouseGrabberItem() is stable
assert c._organization.snapshot()==before and c.selectedCapsuleIds==selected
# Reverse direction without release, then return to tail and release once.
for _ in range(6): wheel(target,120)
assert ghost.isVisible()
scroll_end(target)
last_y=grid.property("contentY")
QTest.mouseRelease(w,Qt.LeftButton,Qt.NoModifier,target)
wait_until(lambda:c._organization.revision==revision+1)
assert not ghost.isVisible()
assert c.selectedCapsuleIds==selected
assert c._organization.children[""].index(ids[1])>=65
assert c._organization.children[""].index(ids[2])==c._organization.children[""].index(ids[1])+1
assert grid.property("contentY")>last_y-grid.height()*2, "drop unexpectedly jumped to top"
c.layoutHistory(False); wait_until()
assert c._organization.snapshot()==before
c.layoutHistory(True); wait_until()
assert c._organization.children[""].index(ids[1])>=65

# Actual fresh press then wheel (no initial move) is an intentional drag,
# and Escape cancels without click, mutation, or lost selection.
show_top(); c.clearCapsuleSelection(); c.toggleTargetSelection(3); wait_until()
before=c._organization.snapshot(); selected=c.selectedCapsuleIds[:]
source=item("grid-card-"+ids[3]); p=pos(source)
QTest.mousePress(w,Qt.LeftButton,Qt.NoModifier,p); wheel(p)
wait_until(lambda:ghost.isVisible())
QTest.keyClick(w,Qt.Key_Escape)
wait_until(lambda:not ghost.isVisible())
QTest.mouseRelease(w,Qt.LeftButton,Qt.NoModifier,p); wait_until()
assert c._organization.snapshot()==before and c.selectedCapsuleIds==selected and c.targetGridVisible

# Checked capsule into a visible folder, with original source scrolled far away.
# From bottom start an unchecked capsule and wheel back to the folder region.
scroll_end(gesture_point(),held=False)
tail=next(token for token in reversed(row_tokens()) if token in ids and find("grid-card-"+token) is not None)
source,target=start_drag(tail); scroll_end(target,down=False)
assert not isValid(source) and ghost.isVisible()
dest=pos(item("grid-card-"+folder_a))
QTest.mouseMove(w,dest,20); QTest.mouseRelease(w,Qt.LeftButton,Qt.NoModifier,dest)
wait_until(lambda:tail in c._organization.children[folder_a])
assert c.selectedCapsuleIds==selected
# Breadcrumb move should receive the retained grab outside viewport.
c.openFolder(folder_a); wait_until()
source,target=start_drag(tail); crumb=pos(item("breadcrumb-"))
QTest.mouseMove(w,crumb,20); QTest.mouseRelease(w,Qt.LeftButton,Qt.NoModifier,crumb)
wait_until(lambda:tail in c._organization.children[""])
c.openFolder(""); wait_until()
show_top()
# Ordinary checkbox, Ctrl body click and Shift range still work; right-click
# after a left interaction remains exactly one context menu.
c.clearCapsuleSelection(); wait_until()
visible=[token for token in row_tokens() if token in ids and find("grid-card-"+token) is not None]
a,b,third=visible[:3]
QTest.mouseClick(w,Qt.LeftButton,Qt.NoModifier,pos(item("selection-check-"+a)))
wait_until(lambda:a in c.selectedCapsuleIds)
QTest.mouseClick(w,Qt.LeftButton,Qt.ControlModifier,pos(item("grid-card-"+b)))
wait_until(lambda:b in c.selectedCapsuleIds)
assert set(c.selectedCapsuleIds)=={a,b}
QTest.mouseClick(w,Qt.LeftButton,Qt.ControlModifier | Qt.ShiftModifier,pos(item("grid-card-"+third)))
wait_until(lambda:third in c.selectedCapsuleIds)
assert set(c.selectedCapsuleIds)=={a,b,third}
QTest.mouseClick(w,Qt.RightButton,Qt.NoModifier,pos(item("grid-card-"+a)))
wait_until(lambda:w.property("activeGridContextMenuName")=="card-menu-"+a)
QMetaObject.invokeMethod(w,"closeGridContextMenu")
wait_until(lambda:w.property("activeGridContextMenuName")=="")
print("GUI 1.8.3 long drag OK",flush=True)
app.removeEventFilter(context_filter)
w.setVisible(False);w.deleteLater();QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete);app.processEvents()
