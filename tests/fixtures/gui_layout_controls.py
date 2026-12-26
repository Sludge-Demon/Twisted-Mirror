"""Load Main.qml and exercise global layout controls and folder picker."""
import json
import sys
import time
from dataclasses import replace
from pathlib import Path
from threading import Event

from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtTest import QTest

from twisted_mirror import organization
from twisted_mirror.gui import configure_qt_style
from twisted_mirror.host_formats import HostInfo
from twisted_mirror.layout_storage import parse_layout
from twisted_mirror.media_controller import MediaController
from twisted_mirror.metadata_controller import MetadataController
from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images
from twisted_mirror.qt_controller import AppController
from twisted_mirror.settings import SettingsStore


configure_qt_style()
app = QGuiApplication([])
c = AppController()
c.saveSettings({"layout_save_mode": "manual", "master_sound_enabled": False, "audio_muted": True, "audio_volume": 0})
media = MediaController()
metadata = MetadataController()
engine = QQmlApplicationEngine()
for key, obj in (("controller", c), ("mediaController", media), ("metadataController", metadata)):
    engine.rootContext().setContextProperty(key, obj)
engine.load(QUrl.fromLocalFile(str(Path.cwd() / "src/twisted_mirror/qml/Main.qml")))
w, = engine.rootObjects()


def wait(predicate=lambda: True, seconds=6):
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


def rect(it):
    top = it.mapToScene(QPointF(0, 0))
    return top.x(), top.y(), top.x() + it.width(), top.y() + it.height()


def within(inner, outer, tolerance=1.5):
    return (inner[0] >= outer[0] - tolerance and inner[1] >= outer[1] - tolerance
            and inner[2] <= outer[2] + tolerance and inner[3] <= outer[3] + tolerance)


def click(it, button=Qt.LeftButton):
    p = it.mapToScene(QPointF(it.width() / 2, it.height() / 2))
    QTest.mouseClick(w, button, Qt.NoModifier, QPoint(round(p.x()), round(p.y())))


def close_dialog(dialog, method="reject"):
    assert QMetaObject.invokeMethod(dialog, method)
    wait(lambda: not dialog.property("opened"))


def footer_button(dialog, text):
    return next(it for it in visual(dialog.property("footer"))
                if it.property("text") == text and it.property("down") is not None)


def dismiss_notice():
    notice = next(obj for obj in w.findChildren(QObject)
                  if obj.property("opened") and obj.property("messageText") is not None)
    close_dialog(notice, "accept")


def check_toolbar_geometry(expected=None):
    row = item("mainToolbarRow")
    save = item("saveTargetLayoutButton")
    children = [it for it in row.childItems() if it.property("text") is not None and it.isVisible()]
    names = [it.property("text") for it in children]
    assert names == (expected or ["Add Files", "Open Host", "Open Targets", "Save Layout", "Embed",
                     "[Un]Lock All", "Extract All", "Remove All", "Verify", "Manifest",
                     "Edit Metadata", "Settings"]), names
    assert save.parentItem() == row and save.height() == children[0].height() == 36
    for index, control in enumerate(children):
        assert within(rect(control), rect(row)), (control.property("text"), rect(control), rect(row))
        assert within(rect(control), (0, 0, w.width(), w.height())), (control.property("text"), rect(control), w.width())
        assert control.width() >= 42, (control.property("text"), control.width())
        if index:
            assert rect(children[index - 1])[2] <= rect(control)[0] + 1.5
        assert control.property("contentItem").property("text") == control.property("text")
        assert control.property("operationDescription")
    assert save.property("hoverEnabled")
    return save


def check_footer():
    status = item("layoutSaveStatus")
    separator = item("layoutStatusSeparator")
    op = item("operationStatusLabel")
    right = item("capsuleStatusLabel")
    bottom = item("bottomStatusRow")
    assert status.isVisible() == separator.isVisible()
    if status.isVisible():
        assert separator.property("text") == "·"
        assert 0 <= rect(separator)[0] - rect(op)[2] <= 12
        assert 0 <= rect(status)[0] - rect(separator)[2] <= 12
        assert within(rect(status), rect(bottom)), (rect(status), rect(bottom))
        assert rect(status)[2] <= rect(right)[0]
    assert within(rect(right), rect(bottom)), (rect(right), rect(bottom))
    return status


wait()
for size in (1280, 1080):
    w.setWidth(size)
    wait()
    save = check_toolbar_geometry()
    assert save.isVisible() and not save.isEnabled()
    assert not check_footer().isVisible()

# Reproduce oversized natural button widths on every platform, including
# normal Linux Qt fonts. A Windows offscreen fallback produced a 1698 px
# natural row at 1280 px before adaptive sizing. Exercise the length-based
# width allocator rather than weakening the real geometry assertions.
toolbar = item("mainToolbarRow")
buttons = [it for it in toolbar.childItems() if it.property("text") is not None and it.isVisible()]
original_fonts = [it.property("font") for it in buttons]
try:
    for button in buttons:
        enlarged = button.property("font")
        enlarged.setPixelSize(28)
        button.setProperty("font", enlarged)
    wait()
    for size in (1280, 1080):
        w.setWidth(size)
        wait()
        natural_width = toolbar.property("naturalWidthTotal") + toolbar.property("spacing") * (len(buttons) - 1)
        assert natural_width >= 1600 and natural_width > size, (natural_width, size)
        save = check_toolbar_geometry()
        assert any(it.width() < it.implicitWidth() and it.property("contentItem").property("truncated")
                   for it in buttons)
        print("Adaptive toolbar", size, round(natural_width), "->", round(toolbar.width()), flush=True)
finally:
    for button, original in zip(buttons, original_fonts):
        button.setProperty("font", original)
wait()
save = check_toolbar_geometry()
# Exercise the editor's draft, Cancel, save, reset, and actual ObjectModel
# reordering; all menu-bearing button instances must be retained.
default_order = list(c.toolbarOrder)
default_names = [it.property("text") for it in buttons]
settings = w.findChild(QObject, "settingsDialog")
editor = w.findChild(QObject, "toolbarOrderDialog")


def open_editor():
    if not settings.property("opened"):
        assert QMetaObject.invokeMethod(settings, "open")
        wait(lambda: settings.property("opened"))
    assert QMetaObject.invokeMethod(w.findChild(QObject, "editToolbarOrderButton"), "clicked")
    wait(lambda: editor.property("opened"))
    return item("toolbarOrderList")


listing = open_editor()
assert listing.property("count") == 12
assert not item("toolbarMoveUp").isEnabled()
click(item("toolbarMoveDown"))
assert listing.property("currentIndex") == 1
close_dialog(editor)
assert settings.property("toolbarOrderDraft").toVariant() == default_order
listing = open_editor()
click(item("toolbarMoveDown"))
close_dialog(editor, "accept")
custom = default_order[:]
custom[:2] = custom[1::-1]
custom_names = default_names[:]
custom_names[:2] = custom_names[1::-1]
assert settings.property("toolbarOrderDraft").toVariant() == custom
assert c.toolbarOrder == default_order
close_dialog(settings)
assert c.toolbarOrder == default_order

listing = open_editor()
click(item("toolbarMoveDown"))
close_dialog(editor, "accept")
close_dialog(settings, "accept")
wait(lambda: c.toolbarOrder == custom)
for size in (1280, 1080):
    w.setWidth(size)
    wait()
    check_toolbar_geometry(custom_names)
assert {it.property("toolbarCommandId"): it for it in toolbar.childItems() if it.property("toolbarCommandId")} == {
    it.property("toolbarCommandId"): it for it in buttons
}
# Menus anchor below their relocated button instead of the original position.
for button_name, menu_name in (("genericTargetsButton", "genericTargetsMenu"), ("openTargetsButton", "openTargetsMenu")):
    picker = item(button_name)
    menu = w.findChild(QObject, menu_name)
    click(picker)
    wait(lambda menu=menu: menu.property("opened"))
    popup_content = menu.property("contentItem")
    assert abs(rect(popup_content)[0] - rect(picker)[0]) < 22
    close_dialog(menu, "close")
# Unrelated settings saves preserve the custom order.
c.saveAudioState(0, True)
assert c.toolbarOrder == custom
assert SettingsStore().load().toolbar_order == custom

# Reset stages defaults but cannot change toolbar until parent Settings OK.
listing = open_editor()
click(item("toolbarRestoreDefault"))
close_dialog(editor, "accept")
assert c.toolbarOrder == custom
close_dialog(settings)
assert c.toolbarOrder == custom
listing = open_editor()
click(item("toolbarRestoreDefault"))
close_dialog(editor, "accept")
close_dialog(settings, "accept")
wait(lambda: c.toolbarOrder == default_order)
save = check_toolbar_geometry()

# The save button has a fixed global parent, even without any HOST loaded.
assert item("operationStatusLabel").property("text") == "Ready"
hover_pos = save.mapToScene(QPointF(save.width() / 2, save.height() / 2))
QTest.mouseMove(w, QPoint(round(hover_pos.x()), round(hover_pos.y())))
wait(lambda: save.property("hovered"))
QTest.mouseMove(w, QPoint(2, 2))
wait(lambda: not save.property("hovered"))

temp = Path(sys.argv[1])
temp.mkdir(exist_ok=True)
host = temp / "host.png"
Image.new("RGB", (22, 22), "navy").save(host)
files = []
for i in range(3):
    path = temp / f"target{i}.png"
    Image.new("RGB", (15 + i, 18), "green").save(path)
    files.append(path)
bundle = temp / "bundle.png"
ids = embed_images(host, files, bundle, BuildOptions("standard_text", 65536)).details["capsule_ids"]
# Legacy layout migration is saveable even without a dirty edit.
legacy = organization.sidecar_path(bundle)
legacy.write_text(json.dumps({"version": 1, "folders": {}, "children": {"": ids}, "sort_modes": {}}), encoding="utf-8")

c.loadHost(QUrl.fromLocalFile(str(host)))
wait(lambda: c.hasHost and not c.busy)
assert not save.isEnabled() and not check_footer().isVisible()
c.loadHost(QUrl.fromLocalFile(str(bundle)))
wait(lambda: c.capsuleCount == 3 and not c.busy)
status = check_footer()
assert status.property("text") == "Legacy layout imported" and save.isEnabled()
click(save)
wait(lambda: not c.layoutSaving and not c.legacyLayoutImported)
assert not legacy.exists()
assert status.property("text") == "Layout saved" and not save.isEnabled()

# Status bindings also convey Fast MKV and read-only state without TARGET
# controls. Native backend fast-save behavior is tested separately.
original_fast = c._layout_fast
c._layout_fast = True
c.stateChanged.emit()
wait()
assert "Fast MKV" in status.property("text")
c._layout_fast = original_fast
original_index = c._capsule_index_data
assert isinstance(original_index.png_info, HostInfo)
c._capsule_index_data = replace(original_index, png_info=replace(original_index.png_info, read_only_reason="fixture"))
c.stateChanged.emit()
wait()
assert status.property("text") == "Layout read-only" and not save.isEnabled()
c._capsule_index_data = original_index
c._organization.error = "fixture malformed layout"
c.stateChanged.emit()
wait()
assert status.property("text") == "Layout unavailable" and not save.isEnabled()
c._organization.error = ""
c.stateChanged.emit()

# Dirty edits remain visible and saveable after switching to Focus or the
# pending-files view (which previously hid all layout controls).
c.showTargetGrid()
c.createFolder("Draft")
wait(lambda: c.layoutDirty)
assert status.property("text") == "Unsaved layout" and save.isEnabled()
folder = next(iter(c._organization.folders))
c.focusTarget(0)
wait(lambda: not c.targetGridVisible)
assert check_footer().isVisible() and save.isEnabled()
QTest.keyClick(w, Qt.Key_S, Qt.ControlModifier)
wait(lambda: not c.layoutDirty and not c.layoutSaving)
c.showTargetGrid()
c.renameFolder(folder, "Pending draft")
wait(lambda: c.layoutDirty)
c.loadTarget(QUrl.fromLocalFile(str(files[0])))
wait(lambda: c.hasTarget and not c.operationActive)
assert not c.organizationReady and c.layoutCanSave and save.isEnabled() and check_footer().isVisible()
click(save)
wait(lambda: not c.layoutDirty and not c.layoutSaving)
assert parse_layout(bundle)["folders"][folder] == "Pending draft"
c.clearAllTargets()
wait(lambda: c.currentTargetIsCapsule)

# An arbitrarily long job message cannot push status/capsule text out of view.
original_status = c._status
c._status = "Inspecting host " + ("W" * 200)
c.stateChanged.emit()
wait()
assert item("operationStatusLabel").property("truncated")
check_footer()
c._status = original_status
c.stateChanged.emit()

# Background save and edits while saving retain their existing semantics.
c.renameFolder(folder, "Save first")
real = organization.replace_layout
entered = Event()
release = Event()

def held(*args, **kwargs):
    entered.set()
    if not release.wait(10):
        raise AssertionError("test save was never released")
    return real(*args, **kwargs)

organization.replace_layout = held
try:
    click(save)
    wait(lambda: entered.is_set() and c.layoutSaving)
    assert "Saving layout" in status.property("text")
    c.renameFolder(folder, "Save newer")
    wait(lambda: "newer edits" in status.property("text"))
    assert save.isEnabled()
finally:
    release.set()
    organization.replace_layout = real
wait(lambda: not c.layoutSaving)
assert c.layoutDirty and save.isEnabled()
click(save)
wait(lambda: not c.layoutDirty and not c.layoutSaving)
assert parse_layout(bundle)["folders"][folder] == "Save newer"

# External layout replacement creates a real conflict. Recovery still opens
# the existing explicit confirmation and retains the unsaved draft globally.
c.renameFolder(folder, "Conflict draft")
external = organization.Organization(bundle, ids)
external.create("External")
click(save)
wait(lambda: not c.layoutSaving and c.layoutRebaseAvailable)
dismiss_notice()
assert "failed" in status.property("text") and save.isEnabled()
c.loadTarget(QUrl.fromLocalFile(str(files[1])))
wait(lambda: c.hasTarget and not c.operationActive)
assert not c.organizationReady and c.layoutRebaseAvailable
recovery = item("layoutReloadKeepButton")
assert recovery.isVisible() and within(rect(recovery), rect(item("bottomStatusRow")))
assert rect(recovery)[2] <= rect(item("capsuleStatusLabel"))[0]
draft = c._organization.snapshot()
click(recovery)
rebase = w.findChild(QObject, "layoutRebaseDialog")
wait(lambda: rebase.property("opened"))
close_dialog(rebase)
assert c._organization.snapshot() == draft
click(recovery)
wait(lambda: rebase.property("opened"))
close_dialog(rebase, "accept")
wait(lambda: not c.operationActive and not c.layoutRebaseAvailable)
dismiss_notice()
assert c.layoutDirty and "verified save needed" in status.property("text")
assert c._organization.snapshot() == draft and save.isEnabled()
click(save)
wait(lambda: not c.layoutDirty and not c.layoutSaving)
assert parse_layout(bundle)["folders"][folder] == "Conflict draft"
c.clearAllTargets()
wait(lambda: c.currentTargetIsCapsule)

# Dialog geometry and stable folder destination IDs. Build two branches with
# the same long leaf names and enough entries to give a scrolling dropdown.
parents, leaves = [], []
for branch in ("One", "Two"):
    c.openFolder("")
    c.createFolder(branch)
    parent = next(t for t, name in c._organization.folders.items() if name == branch)
    parents.append(parent)
    c.openFolder(parent)
    for level in range(4):
        c.createFolder(f"Same leaf {level} — " + "W" * 100)
        parent = next(t for t in c._organization.children[parent] if t.startswith("folder:"))
        c.openFolder(parent)
    leaves.append(parent)
c.openFolder("")
for i in range(23):
    c.createFolder(f"Destination {i:02} — " + "W" * 20)

c.clearCapsuleSelection()
c.toggleTargetSelection(0)
move = w.findChild(QObject, "moveToFolderDialog")
assert move is not None


def move_open():
    QTest.keyClick(w, Qt.Key_M, Qt.ControlModifier | Qt.ShiftModifier)
    wait(lambda: move.property("opened"))


def choose(token):
    choice = item("moveFolderChoice")
    index = next(i for i, row in enumerate(c.folderChoices) if row["id"] == token)
    choice.setProperty("currentIndex", index)
    wait()
    assert choice.property("currentValue") == token
    return choice


def dialog_geometry():
    choice = item("moveFolderChoice")
    width = move.property("width")
    assert abs(choice.width() - move.property("availableWidth")) <= 1
    assert choice == move.property("contentItem")
    x, y = move.property("x"), move.property("y")
    bounds = (x, y, x + width, y + move.property("height"))
    assert within(bounds, (0, 0, w.width(), w.height()))
    assert within(rect(choice), bounds)
    cancel, ok = footer_button(move, "Cancel"), footer_button(move, "OK")
    assert within(rect(cancel), bounds) and within(rect(ok), bounds)
    assert max(rect(choice)[3], rect(ok)[1]) == rect(ok)[1]
    return choice


move_open()
for width in (1280, 1080):
    w.setWidth(width)
    wait()
    dialog_geometry()
choice = choose(leaves[1])
display = item("moveFolderDisplay")
assert display.property("truncated") and display.property("text").startswith("TARGET / Two")
assert within(rect(display), rect(choice))
click(choice)
popup = next(obj for obj in choice.findChildren(QObject)
             if "Popup" in obj.metaObject().className() and obj.property("opened") is not None)
wait(lambda: popup.property("opened"))
scroll_list = popup.property("contentItem")
assert abs(popup.property("width") - choice.width()) <= 1
assert within(rect(scroll_list), (0, 0, w.width(), w.height()))
assert scroll_list.property("clip") and scroll_list.property("contentHeight") > scroll_list.height()
previous_index = choice.property("highlightedIndex")
QTest.keyClick(w, Qt.Key_Down)
wait(lambda: choice.property("highlightedIndex") == previous_index + 1)
QTest.keyClick(w, Qt.Key_Return)
wait(lambda: not popup.property("opened"))
assert choice.property("currentIndex") == previous_index + 1
choice = choose(leaves[1])
# A modal folder picker must not trigger the global Ctrl+S action.
assert c.layoutDirty
QTest.keyClick(w, Qt.Key_S, Qt.ControlModifier)
wait()
assert c.layoutDirty and not c.layoutSaving
# The selected stable ID survives ordinary state changes and a save.
c.stateChanged.emit()
wait()
assert choice.property("currentValue") == leaves[1]
c.saveLayout()
wait(lambda: not c.layoutSaving)
assert choice.property("currentValue") == leaves[1]
before = c._organization.snapshot()
click(footer_button(move, "Cancel"))
wait(lambda: not move.property("opened"))
assert c._organization.snapshot() == before

move_open()
choose(leaves[1])
click(footer_button(move, "OK"))
wait(lambda: not move.property("opened"))
assert c._organization.parent(ids[0]) == leaves[1]
c.openFolder(leaves[1])
c.selectAllCapsules()
move_open()
choose("")  # empty string is the TARGET root, a valid stable ID
click(footer_button(move, "OK"))
wait(lambda: not move.property("opened"))
assert c._organization.parent(ids[0]) == ""
c.openFolder("")
# Folder context route passes a distinct token rather than the selection.
move.setProperty("token", parents[0])
assert QMetaObject.invokeMethod(move, "open")
wait(lambda: move.property("opened"))
choose(leaves[1])
click(footer_button(move, "OK"))
wait(lambda: not move.property("opened"))
assert c._organization.parent(parents[0]) == leaves[1]

# Closing with a dirty layout still uses the original Save/Discard/Cancel
# guard, and a global status/command must not bypass it.
assert c.layoutDirty
c.clearHost()
leave = w.findChild(QObject, "layoutLeaveDialog")
wait(lambda: leave.property("opened"))
click(item("layoutLeaveCancel"))
wait(lambda: not leave.property("opened"))
assert c.hasHost and c.layoutDirty
c.clearHost()
wait(lambda: leave.property("opened"))
click(item("layoutLeaveDiscard"))
wait(lambda: not c.hasHost)
assert not save.isEnabled() and not check_footer().isVisible()
print("GUI global layout controls OK", w.devicePixelRatio(), flush=True)
w.setVisible(False)
w.deleteLater()
QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
app.processEvents()
