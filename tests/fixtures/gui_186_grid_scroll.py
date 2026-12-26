"""Actual TARGET Grid viewport identity across folders, resets, Focus and pending stacks."""
from __future__ import annotations

import math
import sys
import time
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QGuiApplication, QWheelEvent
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
c.saveSettings({"layout_save_mode": "manual", "gradual_reveal": False,
                "focused_revealing": False, "reveal_with_unlocks": False,
                "animation_style": "none", "master_sound_enabled": False,
                "audio_muted": True, "audio_volume": 0})
media, metadata = MediaController(), MetadataController()
engine = QQmlApplicationEngine()
for name, obj in (("controller", c), ("mediaController", media), ("metadataController", metadata)):
    engine.rootContext().setContextProperty(name, obj)
engine.load(QUrl.fromLocalFile(str(Path.cwd() / "src/twisted_mirror/qml/Main.qml")))
w, = engine.rootObjects()
context_filter = install_target_context_filter(app, w, c.contextGuard)
w.setWidth(1280)
w.setHeight(840)


def wait_until(predicate=lambda: True, seconds=12, pause=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            QTest.qWait(pause)
            return
        QTest.qWait(20)
    raise AssertionError(
        f"timed out after {seconds}s: {c.statusText}; "
        f"operationActive={c.operationActive}, layoutSaving={c.layoutSaving}, "
        f"layoutDirty={c.layoutDirty}"
    )


# UI transitions are short, but cold Windows disk I/O can be much slower
# (e.g. antivirus scanning every target). Check the worker's terminal state
# independently of the expected result so genuine failure is reported
# immediately. The bound is per operation, with no unconditional delay.
IO_TIMEOUT_SECONDS = 180


def wait_for_io(label, result_check, seconds=IO_TIMEOUT_SECONDS):
    started = time.monotonic()
    wait_until(lambda: not c.operationActive and not c.layoutSaving, seconds=seconds)
    assert result_check(), f"{label} failed: {c.statusText}"
    print(f"{label} complete ({time.monotonic()-started:.2f}s)", flush=True)


def visual(root):
    yield root
    for child in root.childItems():
        yield from visual(child)


def item(name):
    matches = [it for it in visual(w.contentItem()) if it.objectName() == name]
    assert len(matches) == 1, (name, len(matches))
    return matches[0]


grid = item("targetGrid")
pane = item("targetImagePane")


def settled():
    wait_until(lambda: not pane.property("viewportRestorePending") and not pane.property("viewportResetPending"))


def pos(ob, x=None, y=None):
    point = ob.mapToScene(QPointF(ob.width()/2 if x is None else x,
                                ob.height()/2 if y is None else y))
    return QPoint(round(point.x()), round(point.y()))


def click(ob, button=Qt.LeftButton):
    QTest.mouseClick(w, button, Qt.NoModifier, pos(ob))
    wait_until()


def key(code, modifiers=Qt.NoModifier):
    QTest.keyClick(w, code, modifiers)
    wait_until()


def wheel(delta=-120):
    point = pos(grid, min(220, grid.width()-25), min(80, grid.height()-25))
    event = QWheelEvent(QPointF(point), QPointF(w.mapToGlobal(point)),
                        QPoint(0, 0), QPoint(0, delta), Qt.NoButton,
                        Qt.NoModifier, Qt.ScrollUpdate, False)
    QCoreApplication.sendEvent(w, event)


def grid_y():
    return float(grid.property("contentY"))


def origin_y():
    return float(grid.property("originY"))


def columns():
    return max(1, math.floor(grid.width()/grid.property("cellWidth")))


def cell_height():
    return float(grid.property("cellHeight"))


def clamp_y(value):
    return max(origin_y(), min(origin_y()+max(0, grid.property("contentHeight")-grid.height()), value))


def row_for(token):
    return c.gridRowForToken(token)


def row_top(row):
    return origin_y() + math.floor(row/columns()) * cell_height()


def top_snapshot():
    relative = max(0, grid_y()-origin_y())
    line = math.floor(relative/cell_height())
    row = min(grid.property("count")-1, line*columns())
    assert row >= 0
    return c.gridRowSnapshot(row)["itemId"], relative - line*cell_height()


def scroll_to(token, offset=0):
    settled()
    row = row_for(token)
    assert row >= 0, token
    grid.setProperty("contentY", clamp_y(row_top(row)+offset))
    wait_until()


def assert_visible(token):
    row = row_for(token)
    assert row >= 0, token
    top = row_top(row)
    assert top >= grid_y()-2 and top + cell_height() - 10 <= grid_y()+grid.height()+2, (
        token, row, top, grid_y(), grid.height(), origin_y())


def assert_anchor(snapshot, tolerance=3):
    token, offset = snapshot
    row = row_for(token)
    assert row >= 0, token
    expected = clamp_y(row_top(row)+offset)
    assert abs(grid_y()-expected) <= tolerance, (token, row, grid_y(), expected, offset, origin_y())


def assert_top():
    assert abs(grid_y()-origin_y()) <= 2, (grid_y(), origin_y())


def enter_folder(token, actual_click=False):
    if actual_click:
        assert_visible(token)
        click(item("grid-card-"+token))
    else:
        c.openFolder(token)
    wait_until(lambda: c.currentFolderId == token and c.targetGridVisible)
    settled()


def parent():
    c.openParentFolder()
    wait_until()
    settled()


def root_folder():
    click(item("breadcrumb-"))
    wait_until(lambda: c.currentFolderId == "")
    settled()


temp = Path(sys.argv[1]).resolve()
temp.mkdir(parents=True, exist_ok=True)
host = temp/"plain.png"
Image.new("RGB", (22, 22), "navy").save(host)
files = []
# Reverse input names so automatic Name sort resets many rows. One hidden
# protected name changes from "Encrypted target" to "zzzz..." during Focus.
for i in range(120):
    file = temp/(f"target{119-i:03}.png" if i != 3 else "zzzz-previously-hidden.png")
    Image.new("RGB", (15+(i%13), 18), (i%255, 90, 110)).save(file)
    files.append(file)
bundle = temp/"bundle.png"
passwords = ["scroll-secret" if i == 3 else None for i in range(len(files))]
embed_images(host, files, bundle, BuildOptions("standard_text", 65536), target_passwords=passwords)
c.loadHost(QUrl.fromLocalFile(str(bundle)))
wait_for_io("Load 120-capsule HOST", lambda: c.capsuleCount == len(files) and not c.busy)
c.showTargetGrid()
settled()
assert_top()
ids = [o.capsule_id for o in c._capsules]
org = c._organization
# Root still has 84+ cards; a deep child has many cards and two subfolders.
for i in range(18):
    org.create(f"folder-{i:02}")
outer = org.create("Outer")
org.create("Sibling")
org.current = outer
inner = org.create("Inner")
empty = org.create("Empty")
org.current = ""
org.move(ids[70:100], outer)
org.move(ids[100:120], inner)
c._emit_target_state()
wait_until()
settled()
assert grid.property("count") >= 84
assert_visible(ids[0])  # Inserting folder rows preserves the prior visible card.

# Enter from a scrolled root, then return: restore the root's exact near-top
# anchor/offset while keeping the exited folder visible. Re-entering restores
# the child's own previous scroll, not the parent's offset.
scroll_to(outer)
assert_visible(outer)
root_anchor = top_snapshot()
enter_folder(outer, actual_click=True)
assert_top()
scroll_to(ids[88], 43)
child_anchor = top_snapshot()
assert grid_y() > origin_y()+2*cell_height()
parent()
assert c.currentFolderId == ""
assert_anchor(root_anchor)
assert_visible(outer)
enter_folder(outer, actual_click=True)
assert_anchor(child_anchor)

# Going into a folder via programmatic folder navigation can happen while its
# card is offscreen. Return to the remembered parent but ensure the exited
# child is brought into view, and handle an empty child without stale offsets.
enter_folder(inner)
assert_top()
scroll_to(ids[112], 17)
parent()
assert c.currentFolderId == outer
assert_visible(inner)
enter_folder(empty)
assert grid.property("count") == 0
assert_top()
parent()
assert_visible(empty)
enter_folder(inner)
assert grid_y() > origin_y()
root_folder()
assert_visible(outer)
assert_anchor(root_anchor)

# Rapid scope changes must invalidate old deferred restores. The final ROOT
# viewport wins, not an earlier child's saved scroll.
c.openFolder(outer)
c.openFolder(inner)
c.openFolder("")
wait_until(lambda: c.currentFolderId == "")
settled()
assert_anchor(root_anchor)

# A reset within the same folder (sorting) follows the old near-top stable
# identity and pixel offset rather than retaining a now-unrelated numeric Y.
scroll_to(ids[30], 37)
sort_anchor = top_snapshot()
old_row = row_for(sort_anchor[0])
c.setGridSort("name")
settled()
assert row_for(sort_anchor[0]) != old_row
assert_anchor(sort_anchor)

# If the primary anchor disappears, a surviving neighbor keeps the viewport
# close to the same part of the list.
neighbor_index = row_for(sort_anchor[0])+1
neighbor = c.gridRowSnapshot(neighbor_index)["itemId"]
org.move([sort_anchor[0]], outer)
c._emit_target_state()
settled()
assert row_for(sort_anchor[0]) == -1
assert row_for(neighbor) >= 0
assert abs(grid_y()-row_top(row_for(neighbor))) < 2*cell_height()

# A real wheel event dispatched while sort restoration is queued wins over
# that stale deferred callback.
c.setGridSort("manual")
assert pane.property("viewportRestorePending"), "sort needs a queued viewport recovery"
wheel(-240)
assert not pane.property("viewportRestorePending"), "wheel must cancel the queued restore"
manual_y = grid_y()
app.processEvents()
settled()
wait_until(pause=180)
assert abs(grid_y()-clamp_y(manual_y)) < 2
assert not pane.property("viewportRestorePending")

# Unlock a name-hidden capsule, leaving it unrevealed and sorted near the
# beginning. Clicking its card decodes it in Focus; the real filename sorts
# to the end. Right-clicking Focus must scroll to that final sorted row.
c.unlockCapsule(3, "scroll-secret", False)
wait_for_io("Unlock protected capsule", lambda: c._capsule_accessible(c._capsules[3]))
c.setGridSort("name")
settled()
assert ids[3] not in c._revealed
row_before = row_for(ids[3])
scroll_to(ids[3])
assert_visible(ids[3])
click(item("grid-card-"+ids[3]))
wait_for_io("Reveal protected capsule", lambda: ids[3] in c._revealed and not c.targetGridVisible)
row_after = row_for(ids[3])
assert row_after > row_before + 40, (row_before, row_after)
selected = c.selectedCapsuleIds[:]
click(item("targetRightGesture"), Qt.RightButton)
wait_until(lambda: c.targetGridVisible)
settled()
assert_visible(ids[3])
assert c.selectedCapsuleIds == selected
assert w.property("activeGridContextMenuName") == ""

# Focus another card and navigate to the last file using the actual shortcut;
# returning with the real Grid button follows the *last viewed file*, not
# the first focused card or the old scroll coordinate.
first = next(r["itemId"] for r in c.targetModel._rows if r["sourceKind"]=="capsule")
scroll_to(first)
click(item("grid-card-"+first))
wait_for_io("Focus first capsule", lambda: not c.targetGridVisible)
key(Qt.Key_End)
wait_for_io("Navigate to last capsule", lambda: c.currentCapsuleId != first)
final_viewed = c.currentCapsuleId
assert row_for(final_viewed) > 40
click(item("targetReturnGridButton"))
wait_until(lambda: c.targetGridVisible)
settled()
assert_visible(final_viewed)

# Gradual Grid reveal remains explicitly allowed to scroll to the presented
# card, superseding an ordinary reset restoration in the same update.
c.saveSettings({"gradual_reveal": True, "follow_reveal_folders": True,
                "grid_reveal_interval_ms": 100})
c.clearCapsuleSelection()
far = next(r for r in c.targetModel._rows if r["sourceKind"]=="capsule" and r["itemId"] not in c._revealed)
# Choose two pending items near the top while the viewport is near the end.
second = next(r for r in c.targetModel._rows if r["sourceKind"]=="capsule" and
              r["itemId"] not in c._revealed and r["itemId"] != far["itemId"])
c.toggleTargetSelection(far["itemIndex"])
c.toggleTargetSelection(second["itemIndex"])
c.revealSelected()
wait_for_io("Gradual Grid reveal", lambda: all(r["itemId"] in c._revealed for r in (far, second)))
settled()
assert_visible(second["itemId"])

# A new HOST session must not inherit the previous root/folder viewport.
# This is a genuine verified layout rewrite of a PNG with 120 capsules.
# Unlike a GUI transition or small decode, cold Windows filesystem scans
# can take much longer than the ordinary 12-second UI assertion deadline.
# Wait for the worker itself to finish, then independently require success.
layout_messages = []
def record_layout_message(title, message):
    layout_messages.append((title, message))
c.messageRequested.connect(record_layout_message)
assert c.layoutDirty
c.saveLayout()
wait_for_io("Verify and save HOST layout", lambda: not c.layoutDirty or bool(layout_messages))
assert not c.layoutDirty, (c.statusText, layout_messages)
c.messageRequested.disconnect(record_layout_message)
c.clearHost()
wait_until(lambda: not c.hasHost)
c.loadHost(QUrl.fromLocalFile(str(bundle)))
wait_for_io("Load 120-capsule HOST", lambda: c.capsuleCount == len(files) and not c.busy)
c.showTargetGrid()
settled()
assert_top()

# Pending recursive folders use the same scope/anchor behavior without
# sharing capsule-session memory. A fresh stack also starts at its top.
c.clearHost()
wait_until(lambda: not c.hasHost)
pending = temp/"Pending"
pending.mkdir()
pending_inner = pending/"Nested"
pending_inner.mkdir()
(pending/"Empty").mkdir()
for i in range(84):
    (pending/f"file{i:03}.txt").write_text(f"payload {i}", encoding="utf-8")
for i in range(24):
    (pending_inner/f"nested{i:03}.txt").write_text(f"nested {i}", encoding="utf-8")
c.loadTargetFolder(QUrl.fromLocalFile(str(pending)))
wait_for_io("Recursively import 108 pending files",
            lambda: c.pendingTreeReady and len(c._target_paths) == 108)
c.showTargetGrid()
settled()
assert_top()
pending_root = next(r["itemId"] for r in c.targetModel._rows if r["name"]=="Pending")
enter_folder(pending_root, actual_click=True)
assert_top()
assert grid.property("count") == 86
pending_nested = next(r["itemId"] for r in c.targetModel._rows if r["name"]=="Nested")
pending_empty = next(r["itemId"] for r in c.targetModel._rows if r["name"]=="Empty")
deep = next(r["itemId"] for r in c.targetModel._rows if r["name"]=="file047.txt")
scroll_to(deep, 23)
pending_anchor = top_snapshot()
parent()
assert_visible(pending_root)
enter_folder(pending_root, actual_click=True)
assert_anchor(pending_anchor)
enter_folder(pending_nested)
assert_top()
parent()
assert_visible(pending_nested)
enter_folder(pending_empty)
assert grid.property("count") == 0
assert_top()
parent()
assert_visible(pending_empty)
# Focus a pending file and navigate to the last pending file, then return.
scroll_to(deep)
click(item("grid-card-"+deep))
wait_until(lambda: not c.targetGridVisible)
key(Qt.Key_End)
wait_until(lambda: not c.targetGridVisible and c._target_index >= 0)
last_pending = str(c._target_paths[c._target_index])
assert last_pending != deep and row_for(last_pending) > 60
click(item("targetReturnGridButton"))
wait_until(lambda: c.targetGridVisible)
settled()
assert_visible(last_pending)
print("GUI stable Grid viewport OK", flush=True)

app.removeEventFilter(context_filter)
w.setVisible(False)
w.deleteLater()
QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
app.processEvents()
