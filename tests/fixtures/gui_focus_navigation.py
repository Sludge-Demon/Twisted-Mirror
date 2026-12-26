"""Focus arrows reveal accessible hidden files in the real QML interface."""
import sys
import threading
import time
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, QPoint, QPointF, Qt, QUrl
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
c.saveSettings({"layout_save_mode": "manual", "auto_reveal_unencrypted": False, "reveal_with_unlocks": False,
                "gradual_reveal": False, "focused_revealing": True,
                "focused_reveal_interval_ms": 1200, "animation_style": "none",
                "master_sound_enabled": False, "audio_muted": True, "audio_volume": 0})
media, metadata = MediaController(), MetadataController()
engine = QQmlApplicationEngine()
for name, obj in (("controller", c), ("mediaController", media), ("metadataController", metadata)):
    engine.rootContext().setContextProperty(name, obj)
engine.load(QUrl.fromLocalFile(str(Path.cwd() / "src/twisted_mirror/qml/Main.qml")))
w, = engine.rootObjects()
context_filter = install_target_context_filter(app, w, c.contextGuard)


def wait_until(predicate=lambda: True, seconds=10, pause=35):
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


def item(window, name):
    return next(i for i in visual(window.contentItem()) if i.objectName() == name)


def click(window, name):
    button = item(window, name)
    assert button.isVisible() and button.isEnabled(), name
    point = button.mapToScene(QPointF(button.width()/2, button.height()/2))
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, QPoint(round(point.x()), round(point.y())))


def placeholder(text):
    label = item(w, "targetFocusPlaceholder")
    assert label.isVisible() and label.property("text") == text


def done(index):
    wait_until(lambda: c.capsuleIndex == index and not c.operationActive and c.currentCapsuleRevealed)


temp = Path(sys.argv[1]); temp.mkdir(exist_ok=True)
host = temp / "host.png"; Image.new("RGB", (22, 22), "navy").save(host)
files = []
for i in range(4):
    path = temp / f"target{i}.png"
    Image.new("RGB", (20+i, 20), (i*20, 100, 150)).save(path)
    files.append(path)
text = temp / "target4.txt"; text.write_text("Test payload.", encoding="utf-8"); files.append(text)
last = temp / "target5.png"; Image.new("RGB", (25,25), "green").save(last); files.append(last)
bundle = temp / "bundle.png"
embed_images(host, files, bundle, BuildOptions("standard_text",65536),
             target_passwords=[None,None,"locked-test","unlocked-test",None,None])
c.loadHost(QUrl.fromLocalFile(str(bundle))); wait_until(lambda: c.capsuleCount == 6 and not c.busy)
ids = [one.capsule_id for one in c._capsules]
c.unlockCapsule(3, "unlocked-test"); wait_until(lambda: not c.operationActive)
assert c._capsule_accessible(c._capsules[3]) and not c._capsule_accessible(c._capsules[2])

# Grid-origin arrow preserves its existing focus transition without revealing.
c.focusTarget(0); c.showTargetGrid(); c.nextTarget()
wait_until(lambda: c.capsuleIndex == 1 and not c.targetGridVisible)
assert not c.currentCapsuleRevealed
placeholder("Hidden · Reveal")
c.revealCapsuleAt(0); done(0)
events = []
c.revealItemPresented.connect(lambda index, effect, volume, grid: events.append((index,volume,grid)))
w.requestActivate(); wait_until()
QTest.keyClick(w, Qt.Key_Right); done(1)
assert Path(QUrl(c.targetSource).toLocalFile()).read_bytes() == files[1].read_bytes()
assert events == [(1,1.0,False)]
click(w, "nextFocusedTargetButton")
wait_until(lambda: c.capsuleIndex == 2)
assert not c.currentCapsuleUnlocked and not c.currentCapsuleRevealed and not c.busy
placeholder("Unlock, then Reveal")
# Protected metadata remains hidden until decode, even though its slot is unlocked.
click(w, "nextFocusedTargetButton"); done(3)
assert Path(QUrl(c.targetSource).toLocalFile()).read_bytes() == files[3].read_bytes()
assert events[-1] == (3,1.0,False)
QTest.keyClick(w, Qt.Key_Right); done(4)
assert c.currentTargetKind == "text"
assert Path(QUrl(c.targetSource).toLocalFile()).read_text() == "Test payload."
QTest.keyClick(w, Qt.Key_Left); done(3)
assert len(events)==3, "already revealed target must not decode/present again"

# Legacy popup's actual next button must stay open while an image is decoded.
c.hideCapsule(1); c.focusTarget(0); wait_until()
assert QMetaObject.invokeMethod(w, "openCurrentFocus")
popup = w.findChild(QObject, "focusWindow")
wait_until(lambda: popup.property("visible"))
original = c._decode_to_cache
entered = threading.Event(); release = threading.Event()
def gated(*args, **kwargs):
    entered.set()
    assert release.wait(8), "worker gate timed out"
    return original(*args, **kwargs)
c._decode_to_cache = gated
try:
    click(popup, "legacyNextTargetButton")
    wait_until(lambda: c.focusNavigationPending and entered.is_set())
    assert popup.property("visible")
    assert item(popup, "legacyFocusLoading").isVisible()
    assert not item(popup,"legacyNextTargetButton").isEnabled()
    # Backend guard matters even if a keyboard repeat makes it past the UI.
    c.viewerNext()
    assert c.capsuleIndex == 1 and c.focusNavigationPending
    release.set(); done(1)
    assert popup.property("visible") and not item(popup,"legacyFocusLoading").isVisible()
    assert events[-1] == (1,1.0,False)
finally:
    release.set()
    c._decode_to_cache = original
click(popup, "legacyNextTargetButton")
wait_until(lambda: c.capsuleIndex == 2 and not popup.property("visible"))
placeholder("Unlock, then Reveal")

# Return to Grid via actual legacy right click while a decode is in flight.
c.hideCapsule(1); c.focusTarget(0); wait_until()
QMetaObject.invokeMethod(w,"openCurrentFocus"); wait_until(lambda:popup.property("visible"))
entered.clear(); release.clear(); c._decode_to_cache = gated
before = len(events)
try:
    click(popup, "legacyNextTargetButton")
    wait_until(lambda:c.focusNavigationPending and entered.is_set())
    point = QPoint(popup.width()//2, popup.height()//2)
    QTest.mouseClick(popup, Qt.RightButton, Qt.NoModifier, point)
    wait_until(lambda:c.targetGridVisible and not popup.property("visible"))
    release.set(); wait_until(lambda:not c.operationActive)
    assert c.targetGridVisible and ids[1] not in c._revealed and len(events)==before
    assert w.property("activeGridContextMenuName")==""
finally:
    release.set(); c._decode_to_cache = original

# Existing focused autoplay countdown can be interrupted with a manual arrow.
# First hidden image 1 presents, then a later queued image 5 must not override
# manual move to locked 2.
c.hideCapsule(5); c.clearCapsuleSelection()
c.toggleTargetSelection(1); c.toggleTargetSelection(5)
c.revealSelected()
wait_until(lambda:c.revealedCapsuleCount and c.capsuleIndex==1 and c.revealCountdownRemainingMs>0)
w.requestActivate(); wait_until()
QTest.keyClick(w,Qt.Key_Right)
wait_until(lambda:c.capsuleIndex==2 and not c.operationActive)
QTest.qWait(1350)
assert c.capsuleIndex==2 and ids[5] not in c._revealed
placeholder("Unlock, then Reveal")
print("GUI focus navigation OK", flush=True)
app.removeEventFilter(context_filter)
w.setVisible(False); w.deleteLater(); QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete); app.processEvents()
