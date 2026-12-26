"""Actual QML settings + Grid reveal, including a model reset into a folder."""
import sys
import time
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QLocale, QMetaObject, QObject, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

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
c.saveSettings({"layout_save_mode":"manual","master_sound_enabled":False,"audio_muted":True,"audio_volume":0})
media, metadata = MediaController(), MetadataController()
engine = QQmlApplicationEngine()
for name, obj in (("controller", c), ("mediaController", media), ("metadataController", metadata)):
    engine.rootContext().setContextProperty(name, obj)
engine.load(QUrl.fromLocalFile(str(Path.cwd() / "src/twisted_mirror/qml/Main.qml")))
w, = engine.rootObjects()

def wait_until(predicate, seconds=8):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
            return
        QTest.qWait(20)
    raise AssertionError("timed out")

def visual(item):
    yield item
    for child in item.childItems():
        yield from visual(child)

def item(name):
    return next(i for i in visual(w.contentItem()) if i.objectName() == name)

# Exercise the real decimal SpinBox and checkbox, including the default,
# locale-aware input, exact stored values, and accepting/canceling the Dialog.
c.saveSettings({"animation_style": "fade", "animation_duration_ms": 1000,
                "random_animation": False, "master_sound_enabled": False})
dialog = w.findChild(QObject, "settingsDialog")
check = w.findChild(QObject, "followRevealFoldersCheck")
gradual = w.findChild(QObject, "gradualRevealCheck")
delay = w.findChild(QObject, "gridRevealInterval")
assert all(obj is not None for obj in (dialog, check, gradual, delay))
field = delay.property("contentItem")


def open_settings(locale_name="en_US"):
    assert QMetaObject.invokeMethod(dialog, "open")
    wait_until(lambda: dialog.property("opened"))
    delay.setProperty("locale", QLocale(locale_name))
    app.processEvents()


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
    p = button.mapToScene(QPointF(button.width()/2, button.height()/2))
    QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, QPoint(round(p.x()), round(p.y())))
    wait_until(lambda: not dialog.property("opened"))


def assert_saved(milliseconds, follow, gradual_enabled=True):
    saved = SettingsStore().load()
    assert c.settings["grid_reveal_interval_ms"] == saved.grid_reveal_interval_ms == milliseconds
    assert c.settings["follow_reveal_folders"] is saved.follow_reveal_folders is follow
    assert c.settings["gradual_reveal"] is saved.gradual_reveal is gradual_enabled


open_settings()
assert check.property("enabled") and check.property("checked")
assert delay.property("enabled") and delay.property("value") == 500
assert delay.property("displayText") == "0.5" and delay.property("stepSize") == 100
assert QMetaObject.invokeMethod(delay, "increase")
assert delay.property("value") == 600 and delay.property("displayText") == "0.6"
assert QMetaObject.invokeMethod(delay, "decrease")
assert delay.property("value") == 500
check.setProperty("checked", False)
enter_amount(Qt.Key_0, Qt.Key_Period, Qt.Key_7)
assert field.property("text") == "0.7"
click_dialog_button("OK")
assert_saved(700, False)

open_settings("de_DE")
assert delay.property("displayText") == "0,7" and not check.property("checked")
enter_amount(Qt.Key_1, Qt.Key_Comma, Qt.Key_3)
assert field.property("text") == "1,3"
click_dialog_button("Cancel")
assert_saved(700, False)

open_settings("de_DE")
enter_amount(Qt.Key_1, Qt.Key_Comma, Qt.Key_3)
click_dialog_button("OK")
assert_saved(1300, False)

open_settings()
check.setProperty("checked", True)
gradual.setProperty("checked", False)
app.processEvents()
assert not check.property("enabled") and not delay.property("enabled")
assert check.property("checked") and delay.property("value") == 1300
click_dialog_button("OK")
assert_saved(1300, True, False)
open_settings()
assert check.property("checked") and not check.property("enabled") and not delay.property("enabled")
gradual.setProperty("checked", True)
app.processEvents()
assert check.property("enabled") and delay.property("enabled")
click_dialog_button("OK")
assert_saved(1300, True)

# Opening/accepting Settings must not round a finer existing preference or
# interpret incomplete decimal input as zero.
c.saveSettings({"grid_reveal_interval_ms": 30})
open_settings()
assert delay.property("value") == 30 and delay.property("displayText") == "0.03"
click_dialog_button("OK")
assert_saved(30, True)
open_settings()
enter_amount(Qt.Key_Period)
click_dialog_button("OK")
assert_saved(30, True)

open_settings()
delay.setProperty("value", 60000)
assert QMetaObject.invokeMethod(delay, "increase")
assert delay.property("value") == 60000
delay.setProperty("value", 0)
assert QMetaObject.invokeMethod(delay, "decrease")
assert delay.property("value") == 0
click_dialog_button("OK")
assert_saved(0, True)
open_settings()
assert delay.property("value") == 0 and delay.property("displayText") == "0.0"
enter_amount(Qt.Key_1, Qt.Key_Period, Qt.Key_3)
click_dialog_button("OK")
assert_saved(1300, True)

# A first/root card, then a nested reveal, then return to root.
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
org = c._organization
outer = org.create("Outer")
org.current = outer
inner = org.create("Inner")
org.current = ""
org.move([ids[1]], inner)
c._emit_target_state()
c.selectAllCapsules()
selected = set(c.selectedCapsuleIds)
# Trigger the real configured Reveal All shortcut in the QML window.
QTest.keyClick(w, Qt.Key_R, Qt.ControlModifier | Qt.ShiftModifier)
wait_until(lambda: c.revealedCapsuleCount == 1 and not c.busy and c._reveal_delay_timer.isActive())
assert c._reveal_delay_timer.interval() == 1300
assert c.currentFolderId == ""
grid = item("targetGrid")
assert grid.property("currentIndex") == c.rowForCapsule(0)
wait_until(lambda: c.revealedCapsuleCount == 2 and not c.busy and c._reveal_delay_timer.isActive())
assert c._reveal_delay_timer.interval() == 1300
assert c.currentFolderId == inner
assert grid.property("currentIndex") == c.rowForCapsule(1)
card = item("grid-card-" + ids[1])
# New delegate must animate even though its reveal token was set on creation.
assert card.property("opacity") < 1.0, card.property("opacity")
assert set(c.selectedCapsuleIds) == selected
wait_until(lambda: c.revealedCapsuleCount == 3 and not c.operationActive)
assert c.currentFolderId == "" and grid.property("currentIndex") == c.rowForCapsule(2)
assert set(c.selectedCapsuleIds) == selected
print("GUI reveal-follow OK", flush=True)
w.setVisible(False)
w.deleteLater()
QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
app.processEvents()
