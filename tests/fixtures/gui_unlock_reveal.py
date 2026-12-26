"""Actual QML Privacy preference and extraction prerequisite unlock routing."""
import sys
import time
from pathlib import Path

from PIL import Image
from PySide6.QtCore import QCoreApplication, QEvent, QMetaObject, QObject, Q_ARG, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtTest import QTest

from twisted_mirror.gui import configure_qt_style
from twisted_mirror.media_controller import MediaController
from twisted_mirror.metadata_controller import MetadataController
from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images
from twisted_mirror.qt_controller import AppController

configure_qt_style()
app=QGuiApplication([])
c=AppController()
c.saveSettings({"layout_save_mode":"manual","auto_reveal_unencrypted":False,
                "gradual_reveal":True,"grid_reveal_interval_ms":35,
                "animation_style":"none","master_sound_enabled":False,
                "audio_muted":True,"audio_volume":0})
media,metadata=MediaController(),MetadataController()
engine=QQmlApplicationEngine()
for name,ob in (("controller",c),("mediaController",media),("metadataController",metadata)):
    engine.rootContext().setContextProperty(name,ob)
engine.load(QUrl.fromLocalFile(str(Path.cwd()/"src/twisted_mirror/qml/Main.qml")))
w,=engine.rootObjects()


def wait_until(predicate=lambda:True,seconds=12,pause=45):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        app.processEvents()
        if predicate():
            QTest.qWait(pause)
            return
        QTest.qWait(20)
    raise AssertionError("timed out")


def visual(ob):
    yield ob
    for child in ob.childItems():
        yield from visual(child)


def item(name):
    value=next((ob for ob in visual(w.contentItem()) if ob.objectName()==name),None)
    if value is None:
        value=w.findChild(QObject,name)
    assert value is not None,name
    return value


def invoke(name,*args):
    assert QMetaObject.invokeMethod(w,name,*[Q_ARG("QVariant",x) for x in args])


def accept_notice():
    for ob in w.findChildren(QObject):
        if ob.property("title")=="Extraction complete" and ob.property("opened"):
            QMetaObject.invokeMethod(ob,"accept")
            wait_until()
            return


def submit(name,password):
    field=item(name)
    assert field.property("enabled"),name
    field.setProperty("text",password)
    assert QMetaObject.invokeMethod(field,"accepted")


# The actual settings editor defaults ON, stores OFF, cancels draft changes,
# and the existing reset path restores the new default.
settings=item("settingsDialog")
QMetaObject.invokeMethod(settings,"open");wait_until(lambda:settings.property("opened"))
check=item("revealWithUnlocksCheck")
assert check.property("checked") is True
check.setProperty("checked",False)
QMetaObject.invokeMethod(settings,"accept");wait_until(lambda:not settings.property("opened"))
assert c.settings["reveal_with_unlocks"] is False
QMetaObject.invokeMethod(settings,"open");wait_until(lambda:settings.property("opened"))
assert check.property("checked") is False
check.setProperty("checked",True)
QMetaObject.invokeMethod(settings,"reject");wait_until(lambda:not settings.property("opened"))
assert c.settings["reveal_with_unlocks"] is False
QMetaObject.invokeMethod(settings,"open");wait_until(lambda:settings.property("opened"))
assert QMetaObject.invokeMethod(settings,"loadFields",Q_ARG("QVariant",c.defaultSettings))
assert check.property("checked") is True
QMetaObject.invokeMethod(settings,"accept");wait_until(lambda:not settings.property("opened"))
assert c.settings["reveal_with_unlocks"] is True
# Reset restores unrelated settings too: keep test silent and deterministic.
c.saveSettings({"layout_save_mode":"manual","auto_reveal_unencrypted":False,
                "gradual_reveal":True,"grid_reveal_interval_ms":35,
                "animation_style":"none","master_sound_enabled":False,
                "audio_muted":True,"audio_volume":0})

temp=Path(sys.argv[1]);temp.mkdir(exist_ok=True)
host=temp/"host.png";Image.new("RGB",(22,22),"navy").save(host)
files=[]
for i in range(3):
    f=temp/f"image{i}.png";Image.new("RGB",(12+i,10),(i*25,90,120)).save(f);files.append(f)
bundle=temp/"bundle.png"
embed_images(host,files,bundle,BuildOptions("standard_text",65536),target_passwords=["same","same","other"])
c.loadHost(QUrl.fromLocalFile(str(bundle)));wait_until(lambda:c.capsuleCount==3 and not c.operationActive)
ids=[cap.capsule_id for cap in c._capsules]
events=[]
c.revealItemPresented.connect(lambda index,effect,volume,grid:events.append(index))
selected_output=temp/"selected";selected_output.mkdir()
c.saveSettings({"extracted_output_folder":str(selected_output)})
c.clearCapsuleSelection();c.toggleTargetSelection(0);c.toggleTargetSelection(2)
invoke("beginExtract",False)
wait_until(lambda:w.property("revealPanelOpen"))
assert w.property("pendingExtractScope")=="selected"
# First password unlocks two current-slot members, only one was selected for
# extraction. Neither is revealed as a separate automatic reveal.
submit("unifiedPanelPassword","same")
wait_until(lambda:not c.operationActive)
assert c.unlockedCapsuleCount==2 and not c._revealed and not events
assert w.property("pendingExtractScope")=="selected" and w.property("revealPanelOpen")
assert c.selectedCapsuleIds==[ids[2]]
assert not list(selected_output.iterdir())
# Individual cluster field routes the same extraction-suppression intent.
other=next(row["capsule_id"] for row in c.passwordClusters if row["locked"])
submit("clusterPassword-"+other,"other")
wait_until(lambda:not c.operationActive and len(list(selected_output.iterdir()))==2)
assert (selected_output/files[0].name).read_bytes()==files[0].read_bytes()
assert (selected_output/files[2].name).read_bytes()==files[2].read_bytes()
assert not (selected_output/files[1].name).exists()
assert set(c._revealed)=={ids[0],ids[2]} and not events
assert not w.property("revealPanelOpen") and w.property("pendingExtractScope")==""
accept_notice()

# Extract All likewise waits for every cluster and never launches a reveal
# sequence, even though its actual extraction restores all payloads.
c.lockAllCapsules();wait_until()
all_output=temp/"all";all_output.mkdir()
c.saveSettings({"extracted_output_folder":str(all_output)})
invoke("beginExtract",True);wait_until(lambda:w.property("revealPanelOpen"))
submit("unifiedPanelPassword","same");wait_until(lambda:not c.operationActive)
assert not events and not c._revealed and w.property("pendingExtractScope")=="all"
submit("unifiedPanelPassword","other")
wait_until(lambda:not c.operationActive and len(list(all_output.iterdir()))==3)
assert all((all_output/f.name).read_bytes()==f.read_bytes() for f in files)
assert not events and w.property("pendingExtractScope")==""
accept_notice()

# An auth request started for extraction remains suppressed if that panel
# is closed before the worker finishes; it must not reveal or extract later.
c.lockAllCapsules();wait_until()
cancel_output=temp/"cancel";cancel_output.mkdir()
c.saveSettings({"extracted_output_folder":str(cancel_output)})
c.clearCapsuleSelection();c.toggleTargetSelection(0)
invoke("beginExtract",False);wait_until(lambda:w.property("revealPanelOpen"))
submit("unifiedPanelPassword","same")
invoke("closeRevealPanel",True)
wait_until(lambda:not c.operationActive)
assert c.unlockedCapsuleCount==2 and not c._revealed and not events
assert not list(cancel_output.iterdir()) and w.property("pendingExtractScope")==""

# The same QML unlock function outside extraction now does auto reveal.
c.lockCapsule(0);wait_until()
invoke("requestUnlock","same")
wait_until(lambda:not c.operationActive and ids[0] in c._revealed and ids[1] in c._revealed)
assert set(c._revealed)=={ids[0],ids[1]} and events==[0,1] and c.targetGridVisible
print("GUI unlock reveal OK",flush=True)
w.setVisible(False);w.deleteLater();QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete);app.processEvents()
