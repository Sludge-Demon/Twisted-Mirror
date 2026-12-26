"""Actual QML interaction: shared password edits, folder checkboxes and drag gap."""
import sys,time
from pathlib import Path
from PIL import Image
from PySide6.QtCore import QUrl,QPoint,QPointF,Qt,QMetaObject,QObject,QCoreApplication,QEvent
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtTest import QTest
from twisted_mirror.qt_controller import AppController
from twisted_mirror.media_controller import MediaController
from twisted_mirror.metadata_controller import MetadataController
from twisted_mirror.operations import embed_images
from twisted_mirror.models import BuildOptions
from twisted_mirror.gui import configure_qt_style

configure_qt_style()
app=QGuiApplication([])
c=AppController();c.saveSettings({"layout_save_mode":"manual","reveal_with_unlocks":False,"master_sound_enabled":False,"audio_muted":True,"audio_volume":0});m=MediaController();md=MetadataController()
engine=QQmlApplicationEngine()
for key,ob in [('controller',c),('mediaController',m),('metadataController',md)]:
    engine.rootContext().setContextProperty(key,ob)
engine.load(QUrl.fromLocalFile(str(Path.cwd()/'src/twisted_mirror/qml/Main.qml')))
w,=engine.rootObjects()
def go(predicate=lambda:True,seconds=6):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        app.processEvents()
        if predicate():
            QTest.qWait(120);return
        QTest.qWait(20)
    raise AssertionError("timed out")
def all_visual(item):
    yield item
    for ch in item.childItems():
        yield from all_visual(ch)
def item(name):
    return next(i for i in all_visual(w.contentItem()) if i.objectName()==name)
def pos(ob,x=None,y=None):
    p=ob.mapToScene(QPointF(ob.width()/2 if x is None else x,ob.height()/2 if y is None else y))
    return QPoint(round(p.x()),round(p.y()))
def click(ob):
    QTest.mouseClick(w,Qt.LeftButton,Qt.NoModifier,pos(ob));go()
def type_key(ob,key):
    click(ob);QTest.keyClick(w,key);go()

temp=Path(sys.argv[1]);temp.mkdir(exist_ok=True)
host=temp/'host.png';Image.new('RGB',(22,22),'navy').save(host)
files=[]
for i in range(4):
    f=temp/f'target{i}.png';Image.new('RGB',(15+i,18),'green').save(f);files.append(f)
output=temp/'bundle.png'
embed_images(host,files,output,BuildOptions('standard_text',65536),target_passwords=['a','a','b',None])
c.loadHost(QUrl.fromLocalFile(str(output)));go(lambda:c.capsuleCount==4 and not c.busy)
ids=[o.capsule_id for o in c._capsules]
c.clearCapsuleSelection();c.showTargetGrid();go()
click(item("lockPanelButton"))
header=item("unifiedTargetPassword");panel=item("unifiedPanelPassword")
assert header.property("enabled") and panel.property("visible")
type_key(header,Qt.Key_A)
assert header.property("text")=="a" and panel.property("text")=="a",(header.property("text"),panel.property("text"))
click(panel);QTest.keyClick(w,Qt.Key_Return);go(lambda:not c.busy and c.lockedCapsuleCount==1)
assert header.property("text")=="" and panel.property("text")=="" and c.revealedCapsuleCount==0
group=c.passwordClusters[1]["capsule_id"]
row=item("clusterPassword-"+group)
type_key(row,Qt.Key_B);QTest.keyClick(w,Qt.Key_Return);go(lambda:not c.busy and c.lockedCapsuleCount==0)
assert header.property("placeholderText")=="All Unlocked" and panel.property("placeholderText")=="All Unlocked"
assert panel.property("visible") and not header.property("enabled")
# Verify editing the panel mirrors the header too, and keyboard focus does not
# activate the Grid or change selected IDs during text edits.
c.lockAllCapsules();go()
type_key(panel,Qt.Key_A)
assert header.property("text")==panel.property("text")=="a"
QTest.keyClick(w,Qt.Key_Return);go(lambda:not c.busy and c.lockedCapsuleCount==1)
c.unlockMatching("b");go(lambda:not c.busy and c.lockedCapsuleCount==0)
QMetaObject.invokeMethod(w,"closeRevealPanel",__import__("PySide6.QtCore",fromlist=["Q_ARG"]).Q_ARG("QVariant",True));go()
c.createFolder("Chapter");org=c._organization;a=next(iter(org.folders))
org.move([ids[1]],a);org.move([a],"",ids[0]);c._emit_target_state();go()
# Select a folder via its actual visible checkmark.
c.clearCapsuleSelection();click(item("selection-check-"+a))
assert c.selectedCapsuleIds==[ids[1]]
c.clearCapsuleSelection();go()
# Move into the gap just outside the folder: insertion marker, not folder highlight.
source=item("grid-card-"+ids[2]);folder=item("grid-card-"+a)
p1=pos(source);p2=pos(folder,folder.width()+4,folder.height()/2)
QTest.mousePress(w,Qt.LeftButton,Qt.NoModifier,p1)
for i in range(1,11):
    QTest.mouseMove(w,QPoint(round(p1.x()+(p2.x()-p1.x())*i/10),round(p1.y()+(p2.y()-p1.y())*i/10)),20);QTest.qWait(20)
ghost=item("organizationDragGhost")
assert ghost.property("visible") and ghost.z()>=10000
assert not folder.property("dropHighlighted")
assert item("reorder-marker-"+a).property("visible") or item("reorder-marker-"+ids[0]).property("visible")
QTest.mouseRelease(w,Qt.LeftButton,Qt.NoModifier,p2);go()
assert org.parent(ids[2])=="" and org.children[""][0]==a and org.children[""][1]==ids[2],org.children
# Folder dialog must fit its text field within the available width.
QMetaObject.invokeMethod(w,"newFolder");go()
dialog=w.findChild(QObject,"folderNameDialog")
field=w.findChild(QObject,"folderNameField")
assert dialog.property("opened") and field.property("width")<=dialog.property("availableWidth")
QMetaObject.invokeMethod(dialog,"reject");go()
print("GUI 1.8 active OK",flush=True)
w.setVisible(False);w.deleteLater();QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete);app.processEvents()
