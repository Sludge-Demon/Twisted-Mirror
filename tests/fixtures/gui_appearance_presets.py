"""Exercise the actual Settings > Color Schemes preset selector and storage."""
import time
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine, QJSValue
from PySide6.QtTest import QTest

from twisted_mirror.gui import configure_qt_style
from twisted_mirror.media_controller import MediaController
from twisted_mirror.metadata_controller import MetadataController
from twisted_mirror.qt_controller import AppController
from twisted_mirror.settings import SettingsStore


DEFAULT = {
    "background": "#111419", "panel": "#191e26", "raised": "#222936",
    "line": "#394354", "text": "#e8edf5", "muted": "#9da8b8",
    "accent": "#8da7ff", "selection": "#8da7ff", "check": "#8da7ff",
}
ROLES = ("background", "panel", "raised", "line", "text", "muted", "accent")
NAMES = ["Presets…", "Coral", "Jade", "Parchment", "Midnight", "Amethyst",
         "Ember", "Evergreen", "Glacier", "Bordeaux", "Obsidian"]
FULL = [
    "#0b1220 #132139 #1b2d48 #3a5275 #e8f0ff #a4b8d3 #72b7ff",
    "#150e21 #21172e #30223e #56436a #f3eaff #bda9d5 #c9a6ff",
    "#1a100d #271a15 #36251d #644332 #fff0e3 #c9ab96 #ffaa70",
    "#0d1814 #17271f #24382f #425c4d #eaf6ec #a7c4af #acde87",
    "#0e1a20 #182831 #233944 #486574 #e5f8fc #a4c3cf #75dde9",
    "#1e0f17 #2d1722 #3c2230 #6a4053 #fdecf1 #cda4af #f89ab4",
    "#090909 #131313 #222222 #646464 #f5f5f5 #c0c0c0 #e7e7e7",
]


def expected(index):
    if index == 0:
        return dict(DEFAULT)
    if index <= 3:
        colors = dict(DEFAULT)
        accent = ("#ff6d75", "#5cc9a5", "#d4ad6d")[index - 1]
    else:
        colors = dict(zip(ROLES, FULL[index - 4].split()))
        accent = colors["accent"]
    colors.update(accent=accent, selection=accent, check=accent)
    return colors


# Use deliberately nondefault starting colors (including split selection/
# checkmark), so cancel is proven to restore the user's prior custom palette.
initial = dict(DEFAULT, background="#121417", panel="#20262c", selection="#98bfaa", check="#e4a866")
configure_qt_style()
app = QGuiApplication([])
c = AppController()
c.saveSettings({"appearance_colors": initial, "master_sound_enabled": False,
                "audio_muted": True, "audio_volume": 0})
media = MediaController()
metadata = MetadataController()
engine = QQmlApplicationEngine()
for key, obj in (("controller", c), ("mediaController", media), ("metadataController", metadata)):
    engine.rootContext().setContextProperty(key, obj)
engine.load(QUrl.fromLocalFile(str(Path.cwd() / "src/twisted_mirror/qml/Main.qml")))
w, = engine.rootObjects()


def wait(predicate=lambda: True, seconds=5):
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


def qvalue(value):
    return value.toVariant() if isinstance(value, QJSValue) else value


def click(it):
    p = it.mapToScene(QPointF(it.width() / 2, it.height() / 2))
    QTest.mouseClick(w, Qt.LeftButton, Qt.NoModifier, QPoint(round(p.x()), round(p.y())))


def button(text, root=None):
    return next(it for it in visual(root or w.contentItem())
                if it.property("text") == text and it.isVisible() and it.property("down") is not None)


def rect(it):
    p = it.mapToScene(QPointF())
    return p.x(), p.y(), p.x() + it.width(), p.y() + it.height()


def within(inner, outer):
    return (inner[0] >= outer[0] - 1 and inner[1] >= outer[1] - 1
            and inner[2] <= outer[2] + 1 and inner[3] <= outer[3] + 1)


def root_colors():
    return qvalue(w.property("scheme"))


def saved_colors():
    return SettingsStore().load().appearance_colors


def open_appearance():
    click(button("Color Schemes…"))
    wait(lambda: dialog.property("opened"))
    combo = next(it for it in visual(dialog.property("contentItem")) if it.objectName() == "appearancePresetCombo")
    assert combo.property("count") == len(NAMES)
    assert combo.property("currentText") == NAMES[0]
    assert within(rect(combo), rect(dialog.property("contentItem")))
    return combo


def choose(index):
    # Activate the real ComboBox rather than calling resetColors() directly.
    click(combo)
    popup = next(obj for obj in combo.findChildren(QObject)
                 if "Popup" in obj.metaObject().className() and obj.property("opened") is not None)
    wait(lambda: popup.property("opened"))
    assert within(rect(popup.property("contentItem")), (0, 0, w.width(), w.height()))
    QTest.keyClick(w, Qt.Key_Home)
    wait(lambda: combo.property("highlightedIndex") == 0)
    for _ in range(index):
        QTest.keyClick(w, Qt.Key_Down)
    wait(lambda: combo.property("highlightedIndex") == index)
    QTest.keyClick(w, Qt.Key_Return)
    colors = expected(index)
    wait(lambda: not popup.property("opened") and qvalue(dialog.property("draft")) == colors)
    assert combo.property("currentIndex") == 0
    assert root_colors() == colors
    assert qvalue(w.property("schemePreview")) == colors
    assert w.property("color").name() == colors["background"]
    print("Preset preview", NAMES[index], colors["background"], flush=True)


wait()
w.setWidth(1080)
w.setHeight(680)
wait()
assert c.defaultSettings["appearance_colors"] == DEFAULT
assert root_colors() == initial and saved_colors() == initial
click(button("Settings"))
settings = w.findChild(QObject, "settingsDialog")
dialog = w.findChild(QObject, "appearanceDialog")
wait(lambda: settings.property("opened"))
combo = open_appearance()
actual_presets = qvalue(dialog.property("colorPresets"))
assert [entry["name"] for entry in actual_presets] == NAMES
assert qvalue(dialog.property("draft")) == initial
assert not dialog.property("linkSelection")

# Exercise every one of the ten actual menu entries. All seven new full
# schemes replace all roles, preserve the original three, and remain drafts.
for index in range(1, len(NAMES)):
    choose(index)
    assert c.settings["appearance_colors"] == initial
    assert saved_colors() == initial

# A previous full dark scheme must not leak colors into the original three.
choose(1)
assert qvalue(dialog.property("draft")) == expected(1)
click(button("Reset", dialog.property("contentItem")))
wait(lambda: qvalue(dialog.property("draft")) == DEFAULT)
assert root_colors() == DEFAULT and saved_colors() == initial
click(button("Cancel", dialog.property("footer")))
wait(lambda: not dialog.property("opened"))
assert root_colors() == initial and qvalue(w.property("schemePreview")) == {}
assert c.settings["appearance_colors"] == initial and saved_colors() == initial

# Accept a new full palette, reopen from the same UI and then cancel another
# preview. The accepted map is stored on disk and must survive those actions.
combo = open_appearance()
choose(9)
accepted = expected(9)
click(button("OK", dialog.property("footer")))
wait(lambda: not dialog.property("opened"))
assert c.settings["appearance_colors"] == accepted
assert root_colors() == accepted and saved_colors() == accepted
assert qvalue(w.property("schemePreview")) == {}
combo = open_appearance()
assert qvalue(dialog.property("draft")) == accepted
choose(10)
click(button("Cancel", dialog.property("footer")))
wait(lambda: not dialog.property("opened"))
assert c.settings["appearance_colors"] == accepted and saved_colors() == accepted
assert root_colors() == accepted and qvalue(w.property("schemePreview")) == {}
click(button("OK", settings.property("footer")))
wait(lambda: not settings.property("opened"))
assert saved_colors() == accepted and root_colors() == accepted
assert c.defaultSettings["appearance_colors"] == DEFAULT
print("GUI appearance presets OK", w.devicePixelRatio(), flush=True)
w.setVisible(False)
w.deleteLater()
QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
app.processEvents()
