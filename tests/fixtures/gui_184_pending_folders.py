"""Actual QML interaction: pending recursive folder staging and native pickers."""
import sys
import time
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QMimeData, QObject, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent, QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtTest import QTest

from twisted_mirror.gui import configure_qt_style
from twisted_mirror.context_guard import install_target_context_filter
from twisted_mirror.media_controller import MediaController
from twisted_mirror.metadata_controller import MetadataController
from twisted_mirror.qt_controller import AppController


configure_qt_style()
app = QGuiApplication([])
c = AppController()
c.saveSettings({
    "layout_save_mode": "manual",
    "master_sound_enabled": False,
    "audio_muted": True,
    "audio_volume": 0,
    "encryption_enabled": True,
})
media = MediaController()
metadata = MetadataController()
engine = QQmlApplicationEngine()
for key, obj in (("controller", c), ("mediaController", media), ("metadataController", metadata)):
    engine.rootContext().setContextProperty(key, obj)
engine.load(QUrl.fromLocalFile(str(Path.cwd() / "src/twisted_mirror/qml/Main.qml")))
w, = engine.rootObjects()
context_filter = install_target_context_filter(app, w, c.contextGuard)
w.setWidth(1280)
w.setHeight(900)


def wait(predicate=lambda: True, seconds=8):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            QTest.qWait(70)
            return
        QTest.qWait(20)
    raise AssertionError("timed out")


def visual(root):
    yield root
    for child in root.childItems():
        yield from visual(child)


def item(name):
    matches = [it for it in visual(w.contentItem()) if it.objectName() == name]
    assert len(matches) == 1, (name, len(matches))
    return matches[0]


def object_named(name):
    obj = w.findChild(QObject, name)
    assert obj is not None, name
    return obj


def click(it, button=Qt.LeftButton, modifiers=Qt.NoModifier):
    p = it.mapToScene(QPointF(it.width() / 2, it.height() / 2))
    QTest.mouseClick(w, button, modifiers, QPoint(round(p.x()), round(p.y())))
    wait()


def key(code, modifiers=Qt.NoModifier):
    QTest.keyClick(w, code, modifiers)
    wait()


def rows():
    return list(c.targetModel._rows)


def row(name, source_kind=None):
    found = [r for r in rows() if r["name"] == name and
             (source_kind is None or r["sourceKind"] == source_kind)]
    assert len(found) == 1, (name, rows())
    return found[0]


def card(name):
    return item("grid-card-" + row(name)["itemId"])


def check(name):
    return item("selection-check-" + row(name)["itemId"])


def pending_picker(button, menu, action, dialog_key, folder):
    click(item(button))
    popup = object_named(menu)
    wait(lambda: popup.property("opened"))
    click(item(action))
    dialog = object_named(dialog_key)
    wait(lambda: dialog.property("visible"))
    # Select a real test directory without depending on the visual layout of
    # a platform-specific native dialog. Its accepted signal runs the QML slot.
    assert dialog.setProperty("selectedFolder", QUrl.fromLocalFile(str(folder)))
    assert Path(dialog.property("selectedFolder").toLocalFile()) == folder
    assert QMetaObject.invokeMethod(dialog, "accept")
    wait(lambda: not c.operationActive and not dialog.property("visible"))
    w.requestActivate()
    QTest.qWait(120)
    # Programmatic acceptance (rather than a platform-native button click)
    # can leave the test pointer grab held until the next left click.
    # Click a harmless status label before exercising the next real gesture.
    click(item("operationStatusLabel"))


def drop_paths(paths):
    drop = item("targetFileFolderDropArea")
    p = drop.mapToScene(QPointF(drop.width() / 2, drop.height() / 2))
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)) for path in paths])
    position = QPoint(round(p.x()), round(p.y()))
    enter = QDragEnterEvent(position, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    QCoreApplication.sendEvent(w, enter)
    assert enter.isAccepted()
    move = QDragMoveEvent(position, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    QCoreApplication.sendEvent(w, move)
    assert move.isAccepted()
    event = QDropEvent(p, Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier)
    QCoreApplication.sendEvent(w, event)
    assert event.isAccepted()
    wait(lambda: not c.operationActive)


def toolbar_names():
    toolbar = item("mainToolbarRow")
    return [it.property("text") for it in toolbar.childItems()
            if it.isVisible() and it.property("text") is not None]


def toolbar_control(label):
    return next(it for it in item("mainToolbarRow").childItems() if it.property("text") == label)


def open_folder(name):
    token = row(name, "folder")["itemId"]
    click(card(name))
    wait(lambda: c.currentFolderId == token)
    return token


def root_folder():
    click(item("breadcrumb-"))
    wait(lambda: c.currentFolderId == "")


def set_password(password):
    primary = item("unifiedTargetPassword")
    confirm = item("targetPasswordConfirmation")
    for field in (primary, confirm):
        click(field)
        for char in password:
            QTest.keyClick(w, Qt.Key(ord(char.upper())))
        assert field.property("text") == password
    click(item("targetPasswordSetButton"))
    wait()


def staged_password(file):
    return c._target_passwords[c._target_paths.index(file)]


def right_menu(name, kind):
    click(card(name), Qt.RightButton)
    expected = kind + row(name)["itemId"]
    wait(lambda: w.property("activeGridContextMenuName") == expected)
    return expected


temp = Path(sys.argv[1]).resolve()
temp.mkdir(parents=True, exist_ok=True)
empty = temp / "StandaloneEmpty"
empty.mkdir()
singleton = temp / "Singleton"
singleton.mkdir()
solo = singleton / "solo.txt"
solo.write_text("singleton payload")
chapter = temp / "Chapter"
chapter.mkdir()
nested = chapter / "nested"
nested.mkdir()
(chapter / "empty").mkdir()
for name in ("a.txt", "b.txt", "root.txt"):
    (chapter / name).write_text("chapter payload: " + name)
child = nested / "child.txt"
child.write_text("nested payload")
flat = temp / "flat.txt"
flat.write_text("flat payload")
generic = temp / "GenericSource"
generic.mkdir()
unknown = generic / "opaque.unknownextension"
unknown.write_bytes(b"generic fixture bytes")
source_files = {file: file.read_bytes() for file in temp.rglob("*") if file.is_file()}

wait()
expected_toolbar = ["Add Files", "Open Host", "Open Targets", "Save Layout", "Embed",
                    "[Un]Lock All", "Extract All", "Remove All", "Verify", "Manifest", "Edit Metadata", "Settings"]
assert toolbar_names() == expected_toolbar

# The folder picker can stage even a single empty folder; Embed must not become
# available simply because a directory is present.
pending_picker("openTargetsButton", "openTargetsMenu", "openTargetFolderAction",
               "targetFolderDialog", empty)
wait(lambda: c.pendingTreeReady and c.pendingEntryCount == 1)
assert c.hasPendingFolders and not c.hasTarget and c.targetGridVisible
assert c.targetIndex < 0 and not c.hasCurrentPendingTarget
assert row("StandaloneEmpty", "folder")["itemIndex"] == -1
assert not toolbar_control("Embed").isEnabled()
assert not item("targetLayoutSortBox").isVisible()
# Single folder still supports right click, breadcrumbs and staging-only removal.
menu = right_menu("StandaloneEmpty", "pending-folder-menu-")
click(item("openPendingFolderAction-" + row("StandaloneEmpty")["itemId"]))
wait(lambda: w.property("activeGridContextMenuName") == "" and c.currentFolderId != "")
assert not rows() and c.targetGridVisible
root_folder()
right_menu("StandaloneEmpty", "pending-folder-menu-")
click(item("removePendingFolderAction-" + row("StandaloneEmpty")["itemId"]))
wait(lambda: c.pendingEntryCount == 0)
assert empty.is_dir()

# A folder checkbox representing exactly one file still picks Selection scope;
# current-file scope is unavailable at the root of a folders-only pending stack.
pending_picker("openTargetsButton", "openTargetsMenu", "openTargetFolderAction",
               "targetFolderDialog", singleton)
wait(lambda: c.pendingTreeReady and c.targetCount == 1)
assert c.targetGridVisible and not c.hasCurrentPendingTarget
scope = item("targetPasswordScope")
c.clearCapsuleSelection()
wait(lambda: scope.property("currentIndex") == -1)
assert not item("targetPasswordSetButton").isEnabled()
click(check("Singleton"))
wait(lambda: c.selectedPendingTargetCount == 1 and c.pendingFolderSelected and
     scope.property("currentIndex") == 1)
set_password("recursive-test-password")
assert staged_password(solo) == "recursive-test-password"

# Real DnD events deliver a mixed loose-file and recursive-folder URL list.
drop_paths([flat, chapter])
wait(lambda: c.targetCount == 6 and c.hasPendingFolders and c.targetGridVisible)
assert [r["sourceKind"] == "folder" for r in rows()] == [True, True, False]
assert row("flat.txt")["itemIndex"] >= 0
assert toolbar_names() == expected_toolbar
chapter_id = open_folder("Chapter")
assert not item("targetLayoutSortBox").isVisible()
assert c.folderBreadcrumbs[-1]["id"] == chapter_id
assert set(r["name"] for r in rows()) == {"nested", "empty", "a.txt", "b.txt", "root.txt"}
key(Qt.Key_A, Qt.ControlModifier)
assert c.selectedPendingTargetCount == 4  # current subtree, including nested child, excluding flat/singleton
key(Qt.Key_A, Qt.ControlModifier | Qt.ShiftModifier)
assert c.selectedPendingTargetCount == 0
# Shift selection spans the visible files of the current folder only.
click(card("a.txt"), modifiers=Qt.ControlModifier)
click(card("root.txt"), modifiers=Qt.ShiftModifier)
assert c.selectedPendingTargetCount == 3
key(Qt.Key_A, Qt.ControlModifier | Qt.ShiftModifier)
assert c.selectedPendingTargetCount == 0

# Focus a nested folder's sole file, then return to the same folder's grid.
nested_id = open_folder("nested")
assert c.targetGridVisible and len(rows()) == 1
click(card("child.txt"))
wait(lambda: not c.targetGridVisible)
assert c.hasCurrentPendingTarget and c.currentFolderId == nested_id
assert c.targetIndex == c._target_paths.index(child)
# A single-file folder still has a physical right-click Focus→Grid path.
click(item("targetRightGesture"), Qt.RightButton)
wait(lambda: c.targetGridVisible)
assert c.currentFolderId == nested_id
key(Qt.Key_Up, Qt.AltModifier)
assert c.currentFolderId == chapter_id
root_folder()

# Removing checked files/folders is strictly a staging operation.
key(Qt.Key_A, Qt.ControlModifier | Qt.ShiftModifier)
click(check("Chapter"))
assert c.selectedPendingTargetCount == 4
click(item("clearPendingTargetButton"))
wait(lambda: c.targetCount == 2)
assert not any(r["name"] == "Chapter" for r in rows())
assert chapter.is_dir() and child.is_file()
assert staged_password(solo) == "recursive-test-password"

# Explicit Generic retains its own picker; it is not an implicit mode switch
# on the supported-folder picker.
pending_picker("genericTargetsButton", "genericTargetsMenu", "openGenericFolderAction",
               "genericTargetFolderDialog", generic)
wait(lambda: c.targetCount == 3)
open_folder("GenericSource")
assert row("opaque.unknownextension")["kind"] == "generic"
root_folder()
click(item("clearAllPendingTargetsButton"))
wait(lambda: c.pendingEntryCount == 0 and not c.hasTarget)
assert all(file.read_bytes() == data for file, data in source_files.items())
assert empty.is_dir() and (chapter / "empty").is_dir()
print("GUI 1.8.4 pending folders OK", flush=True)

w.setVisible(False)
w.deleteLater()
QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
app.processEvents()
