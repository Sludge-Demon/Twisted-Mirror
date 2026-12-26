"""Exercise the actual Settings Dialog and all three Focus-return routes with a fake monotonic clock."""
from __future__ import annotations

import math
import sys
import time
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QLocale, QMetaObject, QObject, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QContextMenuEvent, QGuiApplication, QMouseEvent, QWheelEvent
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from twisted_mirror import context_guard
from twisted_mirror.context_guard import install_target_context_filter
from twisted_mirror.gui import configure_qt_style
from twisted_mirror.media_controller import MediaController
from twisted_mirror.metadata_controller import MetadataController
from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images
from twisted_mirror.qt_controller import AppController
from twisted_mirror.settings import SettingsStore

configure_qt_style()
app = QGuiApplication([])
c = AppController()
c.saveSettings({"layout_save_mode": "manual", "master_sound_enabled": False,
                "audio_muted": True, "audio_volume": 0, "gradual_reveal": False,
                "focused_revealing": False, "animation_style": "none"})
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
    p = ob.mapToScene(QPointF(ob.width()/2 if x is None else x,
                            ob.height()/2 if y is None else y))
    return QPoint(round(p.x()), round(p.y()))


dialog = w.findChild(QObject, "settingsDialog")
spin = w.findChild(QObject, "rightClickCooldownSpin")
assert dialog is not None and spin is not None
field = spin.property("contentItem")


def open_settings(locale_name="en_US"):
    assert QMetaObject.invokeMethod(dialog, "open")
    wait_until(lambda: dialog.property("opened"))
    spin.setProperty("locale", QLocale(locale_name))
    app.processEvents()
    assert spin.property("enabled")  # Independent of the Focused Revealing checkbox.


def enter_amount(*keys):
    field.forceActiveFocus()
    app.processEvents()
    QTest.keyClick(w, Qt.Key_A, Qt.ControlModifier)
    for key in keys:
        QTest.keyClick(w, key)
    app.processEvents()


def click_dialog_button(text):
    button = next((b for b in dialog.findChildren(QQuickItem)
                   if b.property("text") == text and b.isVisible()), None)
    assert button is not None, f"Settings {text} button missing"
    QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, pos(button))
    wait_until(lambda: not dialog.property("opened"))


# Verify actual decimal typing and OK (without requiring Return first), Cancel,
# invalid/incomplete text, and a comma-decimal locale.
open_settings()
assert spin.property("displayText") == "0.5" and spin.property("value") == 5
enter_amount(Qt.Key_1, Qt.Key_Period, Qt.Key_7)
assert field.property("text") == "1.7"
click_dialog_button("OK")
assert c.settings["right_click_cooldown_ms"] == 1700
assert SettingsStore().load().right_click_cooldown_ms == 1700
open_settings()
enter_amount(Qt.Key_0, Qt.Key_Period, Qt.Key_0)
click_dialog_button("Cancel")
assert c.settings["right_click_cooldown_ms"] == 1700
assert SettingsStore().load().right_click_cooldown_ms == 1700
open_settings()
enter_amount(Qt.Key_Period)
click_dialog_button("OK")
assert c.settings["right_click_cooldown_ms"] == 1700
open_settings("de_DE")
assert spin.property("displayText") == "1,7"
enter_amount(Qt.Key_2, Qt.Key_Comma, Qt.Key_3)
assert field.property("text") == "2,3"
click_dialog_button("OK")
assert c.settings["right_click_cooldown_ms"] == 2300
assert SettingsStore().load().right_click_cooldown_ms == 2300

# Drive only guard time deterministically (not Qt or wait_until timers).
now = [100.0]
context_guard.time = SimpleNamespace(monotonic=lambda: now[0])
restarted = AppController()
restarted.contextGuard.begin()
restarted.contextGuard.commit()
assert math.isclose(restarted.contextGuard._deadline, 102.3)
restarted.deleteLater()
app.processEvents()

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
c.loadHost(QUrl.fromLocalFile(str(bundle)))
wait_until(lambda: c.capsuleCount == 3 and not c.busy)
ids = [o.capsule_id for o in c._capsules]
c.showTargetGrid()
c.createFolder("Folder")
c.revealAllUnlocked()
wait_until(lambda: c.revealedCapsuleCount == 3 and not c.operationActive)
grid = item("targetGrid")
card_point = pos(item("grid-card-" + ids[2]))
blank_point = pos(grid, grid.width()-20, grid.height()-20)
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


def orphan_events(where):
    global_pos = w.mapToGlobal(where)
    for kind in (QEvent.MouseButtonRelease, QEvent.MouseButtonDblClick, QEvent.MouseButtonRelease):
        pressed = Qt.RightButton if kind == QEvent.MouseButtonDblClick else Qt.NoButton
        QCoreApplication.sendEvent(
            w, QMouseEvent(kind, QPointF(where), QPointF(global_pos),
                           Qt.RightButton, pressed, Qt.NoModifier)
        )
    event = QContextMenuEvent(QContextMenuEvent.Mouse, where, global_pos, Qt.NoModifier)
    event.setAccepted(False)
    QCoreApplication.sendEvent(w, event)
    assert event.isAccepted(), "standalone mouse context notification must be consumed"
    assert_no_menu()


def select_first_two():
    c.clearCapsuleSelection()
    c.toggleTargetSelection(0)
    c.toggleTargetSelection(1)
    wait_until()
    assert set(c.selectedCapsuleIds) == set(ids[:2])
    return c.selectedCapsuleIds[:]


def return_to_grid(route, where):
    selected = select_first_two()
    if route == "inline":
        c.focusTarget(0)
        wait_until(lambda: not c.targetGridVisible)
        QTest.mousePress(w, Qt.RightButton, Qt.NoModifier, where)
        assert not c.targetGridVisible
        QTest.mouseRelease(w, Qt.RightButton, Qt.NoModifier, where)
        wait_until(lambda: c.targetGridVisible and not c.contextGuard._pending)
    elif route == "legacy":
        c.focusTarget(0)
        assert QMetaObject.invokeMethod(w, "openCurrentFocus")
        popup = w.findChild(QObject, "focusWindow")
        wait_until(lambda: popup.property("visible"))
        point = QPoint(popup.width()//2, popup.height()//2)
        QTest.mousePress(popup, Qt.RightButton, Qt.NoModifier, point)
        assert popup.property("visible") and not c.targetGridVisible
        QTest.mouseRelease(popup, Qt.RightButton, Qt.NoModifier, point)
        wait_until(lambda: not popup.property("visible") and c.targetGridVisible and not c.contextGuard._pending)
    else:
        c.focusInTwistedMirror(0)
        popup = w.findChild(QObject, "independentImage")
        wait_until(lambda: popup.property("visible"))
        point = QPoint(popup.width()//2, popup.height()//2)
        QTest.mousePress(popup, Qt.RightButton, Qt.NoModifier, point)
        assert popup.property("visible")
        QTest.mouseRelease(popup, Qt.RightButton, Qt.NoModifier, point)
        wait_until(lambda: not popup.property("visible") and c.targetGridVisible and not c.contextGuard._pending)
    assert c.selectedCapsuleIds == selected
    assert_no_menu()
    return selected


def assert_unrelated_inputs(where, selected):
    global_pos = w.mapToGlobal(where)
    keyboard = QContextMenuEvent(QContextMenuEvent.Keyboard, where, global_pos, Qt.NoModifier)
    assert not context_filter.eventFilter(w, keyboard)
    wheel = QWheelEvent(QPointF(where), QPointF(global_pos), QPoint(0, 0), QPoint(0, -120),
                        Qt.NoButton, Qt.NoModifier, Qt.ScrollUpdate, False)
    assert not context_filter.eventFilter(w, wheel)
    check = pos(item("selection-check-" + ids[2]))
    QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, check)
    app.processEvents()
    assert set(c.selectedCapsuleIds) == set(ids)
    QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, check)
    app.processEvents()
    assert c.selectedCapsuleIds == selected


# A nondefault 2.3 s duration persisted through the real locale-aware control.
# All three return mechanisms must use it, and a right press blocked just
# before expiration must not become a valid release afterward.
for route in ("inline", "legacy", "independent"):
    now[0] += 10
    where = blank_point if route == "independent" else card_point
    selected = return_to_grid(route, where)
    assert math.isclose(c.contextGuard._deadline, now[0] + 2.3)
    assert c.contextGuard.isBlocked()
    if route == "inline":
        assert_unrelated_inputs(where, selected)
        deadline = c.contextGuard._deadline
        c.saveSettings({"right_click_cooldown_ms": 0})
        assert c.contextGuard._deadline == deadline and c.contextGuard.isBlocked()
        c.saveSettings({"right_click_cooldown_ms": 2300})
        assert c.contextGuard._deadline == deadline
    now[0] += 1.0  # Longer than the former hardcoded 0.5 seconds.
    QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, where)
    assert_no_menu()
    assert c.selectedCapsuleIds == selected
    now[0] = c.contextGuard._deadline - 0.05
    QTest.mousePress(w, Qt.RightButton, Qt.NoModifier, where)
    now[0] += 0.10
    assert not c.contextGuard.isBlocked()
    QTest.mouseRelease(w, Qt.RightButton, Qt.NoModifier, where)
    assert_no_menu()
    orphan_events(where)
    assert c.selectedCapsuleIds == selected
    QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, where)
    assert_one_menu("blankGridMenu" if route == "independent" else "card-menu-" + ids[2])

# Zero is persisted exactly. A new complete right press can open a menu
# immediately; orphan release, standalone double-click notification, and mouse
# context event still cannot.
open_settings()
enter_amount(Qt.Key_0, Qt.Key_Period, Qt.Key_0)
click_dialog_button("OK")
assert c.settings["right_click_cooldown_ms"] == SettingsStore().load().right_click_cooldown_ms == 0
open_settings()
assert spin.property("value") == 0 and spin.property("displayText") == "0.0"
click_dialog_button("Cancel")
for route in ("inline", "legacy", "independent"):
    now[0] += 10
    where = blank_point if route == "independent" else card_point
    selected = return_to_grid(route, where)
    assert not c.contextGuard.isBlocked()
    assert c.contextGuard._deadline == now[0]
    orphan_events(where)
    assert c.selectedCapsuleIds == selected
    QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, where)
    assert_one_menu("blankGridMenu" if route == "independent" else "card-menu-" + ids[2])

# Asynchronous exposure while the original Focus gesture is still physically
# held at zero cannot turn that release into a new Grid menu.
selected = select_first_two()
c.focusTarget(0)
wait_until(lambda: not c.targetGridVisible)
QTest.mousePress(w, Qt.RightButton, Qt.NoModifier, card_point)
c.showTargetGrid()
wait_until(lambda: c.targetGridVisible and not c.contextGuard._pending)
assert not c.contextGuard.isBlocked()
QTest.mouseRelease(w, Qt.RightButton, Qt.NoModifier, card_point)
assert_no_menu()
assert c.selectedCapsuleIds == selected
QTest.mouseClick(w, Qt.RightButton, Qt.NoModifier, card_point)
assert_one_menu("card-menu-" + ids[2])

print("GUI configurable context cooldown OK", flush=True)
app.removeEventFilter(context_filter)
w.setVisible(False)
w.deleteLater()
QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
app.processEvents()
