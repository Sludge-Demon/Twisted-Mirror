"""Focus→Grid right-button ownership, including delayed releases/context events."""
import sys
import time
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QContextMenuEvent, QGuiApplication, QMouseEvent
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtTest import QTest

from twisted_mirror.gui import configure_qt_style
from twisted_mirror.context_guard import install_target_context_filter
from twisted_mirror.media_controller import MediaController
from twisted_mirror.metadata_controller import MetadataController
from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images
from twisted_mirror.qt_controller import AppController

configure_qt_style()
app = QGuiApplication([])
c = AppController()
c.saveSettings({"layout_save_mode":"manual","master_sound_enabled":False,"audio_muted":True,"audio_volume":0})
media, metadata = MediaController(), MetadataController()
engine = QQmlApplicationEngine()
for name, obj in (("controller", c), ("mediaController", media), ("metadataController", metadata)):
    engine.rootContext().setContextProperty(name, obj)
engine.load(QUrl.fromLocalFile(str(Path.cwd() / "src/twisted_mirror/qml/Main.qml")))
w, = engine.rootObjects()
context_filter = install_target_context_filter(app, w, c.contextGuard)
assert context_filter._target is not None, "filter must resolve TARGET viewport"

def wait_until(predicate=lambda: True, seconds=6):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            QTest.qWait(70)
            return
        QTest.qWait(20)
    raise AssertionError("timed out")

def visual(item):
    yield item
    for child in item.childItems():
        yield from visual(child)

def item(name):
    return next(i for i in visual(w.contentItem()) if i.objectName() == name)

def pos(ob, x=None, y=None):
    p = ob.mapToScene(QPointF(ob.width()/2 if x is None else x, ob.height()/2 if y is None else y))
    return QPoint(round(p.x()), round(p.y()))

menu_generation = 0

def assert_no_menu():
    app.processEvents()
    assert w.property("activeGridContextMenuName") == ""
    assert w.property("gridContextMenuGeneration") == menu_generation

def assert_one_menu(name):
    global menu_generation
    wait_until(lambda: bool(w.property("activeGridContextMenuName")))
    assert w.property("activeGridContextMenuName") == name
    menu_generation += 1
    assert w.property("gridContextMenuGeneration") == menu_generation
    QMetaObject.invokeMethod(w, "closeGridContextMenu")
    wait_until(lambda: w.property("activeGridContextMenuName") == "")

def delayed_release_and_context(where):
    # Windows may dispatch a composed context-menu event separately from release.
    # An unowned release must not be interpreted as any fresh Grid gesture.
    global_pos = w.mapToGlobal(where)
    QCoreApplication.sendEvent(
        w, QMouseEvent(QEvent.MouseButtonRelease, QPointF(where), QPointF(global_pos),
                       Qt.RightButton, Qt.NoButton, Qt.NoModifier)
    )
    event = QContextMenuEvent(QContextMenuEvent.Mouse, where, global_pos, Qt.NoModifier)
    event.setAccepted(False)
    QCoreApplication.sendEvent(w, event)
    assert event.isAccepted(), "mouse-origin context event must be consumed by filter"
    assert_no_menu()


def blocked_gestures(where, selected, check_left=False):
    """No complete duplicate pair, double-click, or held press may leak."""
    assert c.contextGuard.isBlocked()
    delayed_release_and_context(where)
    QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, where)
    assert_no_menu()
    assert c.selectedCapsuleIds == selected
    QTest.mouseDClick(w, Qt.RightButton, Qt.NoModifier, where)
    QTest.mouseRelease(w, Qt.RightButton, Qt.NoModifier, where)
    assert_no_menu()
    assert c.selectedCapsuleIds == selected
    if check_left:
        # Even inside the guard, an unrelated left checkmark works normally.
        check = pos(item("selection-check-" + ids[2]))
        QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, check)
        app.processEvents()
        assert set(c.selectedCapsuleIds) == set(ids)
        QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, check)
        app.processEvents()
        assert c.selectedCapsuleIds == selected
    assert c.contextGuard.isBlocked()
    # Place the held press late in the guard, far enough from the deadline
    # to avoid scheduling jitter making this a fresh press.
    remaining_ms = int((c.contextGuard._deadline - time.monotonic()) * 1000)
    if remaining_ms > 100:
        QTest.qWait(remaining_ms - 100)
    assert c.contextGuard.isBlocked()
    # Hold a blocked press until after expiry. No fresh menu may be armed.
    QTest.mousePress(w, Qt.RightButton, Qt.NoModifier, where)
    wait_until(lambda: not c.contextGuard.isBlocked())
    QTest.mouseRelease(w, Qt.RightButton, Qt.NoModifier, where)
    assert_no_menu()
    assert c.selectedCapsuleIds == selected
    # A context notification by itself is not a fresh click after expiry either.
    delayed_release_and_context(where)


temp = Path(sys.argv[1])
temp.mkdir(exist_ok=True)
host, bundle = temp / "plain.png", temp / "bundle.png"
Image.new("RGB", (22, 22), "navy").save(host)
files = []
for i in range(3):
    f = temp / f"target{i}.png"
    Image.new("RGB", (14+i, 18), "green").save(f)
    files.append(f)
embed_images(host, files, bundle, BuildOptions("standard_text", 65536))
c.saveSettings({"gradual_reveal": False, "focused_revealing": False,
                "animation_style": "none", "master_sound_enabled": False})
c.loadHost(QUrl.fromLocalFile(str(bundle)))
wait_until(lambda: c.capsuleCount == 3 and not c.busy)
ids = [o.capsule_id for o in c._capsules]
c.showTargetGrid()
c.createFolder("Folder")
folder = next(iter(c._organization.folders))
c.revealAllUnlocked()
wait_until(lambda: c.revealedCapsuleCount == 3 and not c.operationActive)
grid = item("targetGrid")
card_point = pos(item("grid-card-" + ids[2]))
blank_point = pos(grid, grid.width()-20, grid.height()-20)

def select_first_two():
    c.clearCapsuleSelection()
    c.toggleTargetSelection(0)
    c.toggleTargetSelection(1)
    wait_until()
    assert set(c.selectedCapsuleIds) == set(ids[:2])
    return c.selectedCapsuleIds[:]

# Inline Focused mode: return over a non-selected card and over blank space.
for where in (card_point, blank_point):
    selected = select_first_two()
    c.focusTarget(0)
    wait_until(lambda: not c.targetGridVisible)
    QTest.mousePress(w, Qt.RightButton, Qt.NoModifier, where)
    QTest.qWait(120)  # Focus must not disappear half-way through the gesture.
    assert not c.targetGridVisible
    QTest.mouseRelease(w, Qt.RightButton, Qt.NoModifier, where)
    wait_until(lambda: c.targetGridVisible)
    assert c.selectedCapsuleIds == selected
    blocked_gestures(where, selected, check_left=(where == card_point))
    # A fresh physical click after the 500 ms interval must work.
    QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, where)
    expected = "card-menu-" + ids[2] if where == card_point else "blankGridMenu"
    assert_one_menu(expected)
    if where == blank_point:
        assert c.selectedCapsuleIds == selected
    else:
        assert c.selectedCapsuleIds == [ids[2]]

# A fresh right click on a folder must open that folder's one context menu.
folder_point = pos(item("grid-card-" + folder))
QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, folder_point)
assert_one_menu("folder-menu-" + folder)

# Legacy selected/focused image viewer: close on owned release, return to Grid,
# keep the original selection, and discard an orphan main-window release.
selected = select_first_two()
c.focusTarget(0)
assert QMetaObject.invokeMethod(w, "openCurrentFocus")
popup = w.findChild(QObject, "focusWindow")
wait_until(lambda: popup.property("visible"))
point = QPoint(popup.width()//2, popup.height()//2)
QTest.mousePress(popup, Qt.RightButton, Qt.NoModifier, point)
QTest.qWait(120)
assert popup.property("visible") and not c.targetGridVisible
QTest.mouseRelease(popup, Qt.RightButton, Qt.NoModifier, point)
wait_until(lambda: not popup.property("visible") and c.targetGridVisible)
assert c.selectedCapsuleIds == selected
blocked_gestures(card_point, selected)
QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, card_point)
assert_one_menu("card-menu-" + ids[2])

# Independent pop-out doesn't change main navigation. Closing it should not
# send a context click through to the underlying Grid either.
selected = select_first_two()
c.focusInTwistedMirror(0)
independent = w.findChild(QObject, "independentImage")
wait_until(lambda: independent.property("visible"))
point = QPoint(independent.width()//2, independent.height()//2)
QTest.mousePress(independent, Qt.RightButton, Qt.NoModifier, point)
QTest.qWait(120)
assert independent.property("visible")
QTest.mouseRelease(independent, Qt.RightButton, Qt.NoModifier, point)
wait_until(lambda: not independent.property("visible"))
assert c.targetGridVisible and c.selectedCapsuleIds == selected
blocked_gestures(blank_point, selected)
QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, blank_point)
assert_one_menu("blankGridMenu")
assert c.selectedCapsuleIds == selected

# Left checkmark remains unaffected by the right-only capture.
QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, pos(item("selection-check-" + ids[2])))
wait_until(lambda: set(c.selectedCapsuleIds) == set(ids))
# A Grid release can queue its popup callback immediately before a mode
# excursion.  Return to the *same* folder/card synchronously before delivery;
# the old epoch must invalidate the queued callback before selection changes.
selected = select_first_two()
QTest.mousePress(w, Qt.RightButton, Qt.NoModifier, card_point)
global_pos = w.mapToGlobal(card_point)
QCoreApplication.sendEvent(
    w, QMouseEvent(QEvent.MouseButtonRelease, QPointF(card_point), QPointF(global_pos),
                   Qt.RightButton, Qt.NoButton, Qt.NoModifier)
)
assert w.property("activeGridContextMenuName") == ""
c.focusTarget(0)
c.showTargetGrid()
app.processEvents()
assert_no_menu()
assert c.selectedCapsuleIds == selected

# An asynchronous Focus→Grid transition during an owned press also guards
# the newly exposed Grid.  No post-expiry release can arm a menu.
selected = select_first_two()
c.focusTarget(0)
wait_until(lambda: not c.targetGridVisible)
QTest.mousePress(w, Qt.RightButton, Qt.NoModifier, card_point)
c.showTargetGrid()
app.processEvents()
assert c.contextGuard.isBlocked()
QTest.mouseRelease(w, Qt.RightButton, Qt.NoModifier, card_point)
assert_no_menu()
assert c.selectedCapsuleIds == selected
wait_until(lambda: not c.contextGuard.isBlocked())
QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, card_point)
assert_one_menu("card-menu-" + ids[2])
# External popout invalidation while a press is held must also protect
# the underlying Grid even though the popout's release handler never runs.
selected = select_first_two()
c.focusInTwistedMirror(0)
wait_until(lambda: independent.property("visible"))
QTest.mousePress(independent, Qt.RightButton, Qt.NoModifier,
                 QPoint(independent.width()//2, independent.height()//2))
independent.close()
app.processEvents()
assert not independent.property("visible") and c.contextGuard.isBlocked()
QTest.mouseRelease(w, Qt.RightButton, Qt.NoModifier, card_point)
assert_no_menu()
assert c.selectedCapsuleIds == selected
wait_until(lambda: not c.contextGuard.isBlocked())
QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, blank_point)
assert_one_menu("blankGridMenu")

# The filter doesn't consume keyboard context requests, or native mouse
# context events elsewhere (e.g. editable controls in the other panel).
keyboard_event = QContextMenuEvent(QContextMenuEvent.Keyboard, card_point,
                                  w.mapToGlobal(card_point), Qt.NoModifier)
assert not context_filter.eventFilter(w, keyboard_event)
outside = QPoint(5, 5)
other_event = QContextMenuEvent(QContextMenuEvent.Mouse, outside,
                               w.mapToGlobal(outside), Qt.NoModifier)
assert not context_filter.eventFilter(w, other_event)
print("GUI context gesture OK", flush=True)
app.removeEventFilter(context_filter)
w.setVisible(False)
w.deleteLater()
QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
app.processEvents()
