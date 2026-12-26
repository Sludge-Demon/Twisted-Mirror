"""Load Main.qml: selected Reveal tooltip, its real action, and autosave preference."""
from __future__ import annotations

import sys
import time
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QLocale, QMetaObject, QObject, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine, QQmlEngine, QQmlProperty
from PySide6.QtTest import QTest

from twisted_mirror.gui import configure_qt_style
from twisted_mirror.media_controller import MediaController
from twisted_mirror.metadata_controller import MetadataController
from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images
from twisted_mirror.qt_controller import AppController
from twisted_mirror.settings import SettingsStore

QLocale.setDefault(QLocale("en_US"))
configure_qt_style()
app = QGuiApplication([])
c = AppController()
c.saveSettings({"layout_save_mode": "manual", "master_sound_enabled": False,
                "audio_muted": True, "audio_volume": 0, "animation_style": "none"})
media, metadata = MediaController(), MetadataController()
engine = QQmlApplicationEngine()
for name, obj in (("controller", c), ("mediaController", media), ("metadataController", metadata)):
    engine.rootContext().setContextProperty(name, obj)
engine.load(QUrl.fromLocalFile(str(Path.cwd() / "src/twisted_mirror/qml/Main.qml")))
w, = engine.rootObjects()


def wait_until(predicate=lambda: True, seconds=8):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        if predicate():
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


# The new persisted default appears in the actual Settings field, while an
# existing chosen value remains editable/persisted when the dialog is reopened.
dialog = w.findChild(QObject, "settingsDialog")
delay = w.findChild(QObject, "layoutSaveDelay")
assert dialog is not None and delay is not None
assert QMetaObject.invokeMethod(dialog, "open")
wait_until(lambda: dialog.property("opened"))
assert c.settings["layout_autosave_delay_ms"] == SettingsStore().load().layout_autosave_delay_ms == 10_000
assert delay.property("value") == 10
delay.setProperty("value", 13)
assert QMetaObject.invokeMethod(dialog, "accept")
wait_until(lambda: not dialog.property("opened"))
assert c.settings["layout_autosave_delay_ms"] == SettingsStore().load().layout_autosave_delay_ms == 13_000
assert QMetaObject.invokeMethod(dialog, "open")
wait_until(lambda: dialog.property("opened"))
assert delay.property("value") == 13
assert QMetaObject.invokeMethod(dialog, "reject")
wait_until(lambda: not dialog.property("opened"))


# Three unlocked capsules (two selected) and one locked capsule (selected).
# Reveal must still skip both the locked and unchecked capsules.
temp = Path(sys.argv[1])
temp.mkdir(exist_ok=True)
host, bundle = temp / "plain.png", temp / "bundle.png"
Image.new("RGB", (22, 22), "navy").save(host)
files = []
for i in range(4):
    f = temp / f"target{i}.png"
    Image.new("RGB", (14+i, 18), "green").save(f)
    files.append(f)
embed_images(host, files, bundle, BuildOptions("standard_text", 65536),
             target_passwords=[None, None, "locked-fixture", None])
c.loadHost(QUrl.fromLocalFile(str(bundle)))
wait_until(lambda: c.capsuleCount == 4 and not c.busy)
ids = [o.capsule_id for o in c._capsules]
c.showTargetGrid()
c.clearCapsuleSelection()
for index in (0, 1, 2):
    c.toggleTargetSelection(index)
wait_until(lambda: c.selectedCapsuleCount == 3)
assert c.lockedCapsuleCount == 1
button = item("targetRevealSelectionButton")
assert button.isVisible() and button.isEnabled()

generic = "Decode and reveal the selected unlocked capsules"
hide = "Hide the selected verified session copies"
prefix = "Decode and reveal in focused mode with "
suffix = " s pause"


def check_tooltip(expected):
    wait_until(lambda: button.property("operationName") == expected)
    # This is the attached tooltip actually read by the component. Do not
    # trigger hover or rely on text/font-dependent screen geometry.
    actual = QQmlProperty.read(button, "ToolTip.text", QQmlEngine.contextForObject(button))
    assert actual == expected, (actual, expected)


for style in ("icons", "text"):
    c.saveSettings({"target_button_style": style})
    wait_until(lambda style=style: button.property("iconMode") == (style == "icons"))
    for gradual in (False, True):
        for focused in (False, True):
            c.saveSettings({"gradual_reveal": gradual, "focused_revealing": focused,
                            "focused_reveal_interval_ms": 5000})
            check_tooltip(prefix + "5" + suffix if not gradual and focused else generic)
            assert button.property("fullText") == "Reveal"
            assert button.property("text") in ({"◉"} if style == "icons" else {"Reveal", "Rev", "V"})
            assert button.isEnabled()


# Configured intervals may contain fractional seconds from persisted preferences,
# despite the current Settings SpinBox using integer seconds.
c.saveSettings({"gradual_reveal": False, "focused_revealing": True})
for milliseconds, seconds_text in ((0, "0"), (4200, "4.2"), (4250, "4.25"),
                                  (4251, "4.251"), (60000, "60")):
    c.saveSettings({"focused_reveal_interval_ms": milliseconds})
    check_tooltip(prefix + seconds_text + suffix)

QLocale.setDefault(QLocale("de_DE"))
c.saveSettings({"focused_reveal_interval_ms": 4250})
check_tooltip(prefix + "4,25" + suffix)
QLocale.setDefault(QLocale("en_US"))
c.saveSettings({"focused_reveal_interval_ms": 1250})
check_tooltip(prefix + "1.25" + suffix)

# Use the actual QML action. The existing dispatch still enters focused mode,
# schedules the requested pause, and reveals only selected, accessible capsules.
# Invoke the button's click through Qt rather than a pixel position: Windows
# offscreen/fontless metrics may change header geometry.
assert QMetaObject.invokeMethod(button, "click")
wait_until(lambda: c._reveal_delay_timer.isActive())
assert c._reveal_focus_mode and not c.targetGridVisible
assert c._reveal_delay_timer.interval() == 1250
wait_until(lambda: c.revealedCapsuleCount == 2 and not c.operationActive)
assert set(c._revealed) == set(ids[:2])
assert set(c.selectedCapsuleIds) == set(ids[:3])
assert c.lockedCapsuleCount == 1
assert not c.selectedCapsulesAllRevealed

# Hide takes precedence independently of both reveal settings, and the same
# button still hides the selected verified session copies.
c.toggleTargetSelection(2)
wait_until(lambda: c.selectedCapsulesAllRevealed)
for gradual in (False, True):
    for focused in (False, True):
        c.saveSettings({"gradual_reveal": gradual, "focused_revealing": focused})
        check_tooltip(hide)
        assert button.property("fullText") == "Hide"
assert QMetaObject.invokeMethod(button, "click")
wait_until(lambda: c.revealedCapsuleCount == 0)
assert c.lockedCapsuleCount == 1 and set(c.selectedCapsuleIds) == set(ids[:2])
check_tooltip(generic)

print("GUI focused Reveal tooltip OK", flush=True)
w.setVisible(False)
w.deleteLater()
QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
app.processEvents()
