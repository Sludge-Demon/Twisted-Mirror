import os,sys,time
from pathlib import Path
from PIL import Image
from PySide6.QtCore import QUrl, QPoint, QPointF, Qt, QMetaObject, Q_ARG, QObject, QCoreApplication, QEvent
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
root=Path.cwd()
engine=QQmlApplicationEngine()
for key,ob in [('controller',c),('mediaController',m),('metadataController',md)]:engine.rootContext().setContextProperty(key,ob)
engine.load(QUrl.fromLocalFile(str(root/'src/twisted_mirror/qml/Main.qml')))
w,=engine.rootObjects()
def go(predicate=lambda:True,seconds=4):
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
 return next(i for i in all_visual(w.contentItem()) if i.objectName()==name and (name not in ("saveTargetLayoutButton","layoutSaveStatus") or i.isVisible()))
def pos(ob):
 p=ob.mapToScene(QPointF(ob.width()/2,ob.height()/2))
 return QPoint(round(p.x()),round(p.y()))
temp=Path(sys.argv[1]);temp.mkdir(exist_ok=True)
host=temp/'host.png';Image.new('RGB',(22,22),'navy').save(host)
files=[]
for i in range(3):
 f=temp/f'target{i}.png';Image.new('RGB',(15+i,18),'green').save(f);files.append(f)
output=temp/'bundle.png';output.unlink(missing_ok=True)
from twisted_mirror.organization import sidecar_path
sidecar_path(output).unlink(missing_ok=True)
embed_images(host,files,output,BuildOptions('standard_text',65536))
c.loadHost(QUrl.fromLocalFile(str(output)));go(lambda:c.capsuleCount==3 and not c.busy)
ids=[o.capsule_id for o in c._capsules];c.showTargetGrid();c.createFolder('Test')
folder=next(iter(c._organization.folders));go()
print('visible',c._visible_capsule_ids(), 'folder',folder, flush=True)
if os.environ.get('TM_CAPTURE_DIR'):
 w.grabWindow().save(str(Path(os.environ['TM_CAPTURE_DIR'])/'grid-1.7.png'))

# toggle second check preserves first
a=item('selection-check-'+ids[1]);QTest.mouseClick(w,Qt.LeftButton,Qt.NoModifier,pos(a));go()
print('check selected',c.selectedCapsuleIds,flush=True)
assert set(c.selectedCapsuleIds)=={ids[0],ids[1]}
# drag both to folder
source=item('grid-card-'+ids[0]);dest=item('grid-card-'+folder)
p1=pos(source);p2=pos(dest)
print('drag',p1,p2,flush=True)
QTest.mousePress(w,Qt.LeftButton,Qt.NoModifier,p1)
for i in range(1,11):
 QTest.mouseMove(w,QPoint(round(p1.x()+(p2.x()-p1.x())*i/10),round(p1.y()+(p2.y()-p1.y())*i/10)),30);QTest.qWait(30)
QTest.mouseRelease(w,Qt.LeftButton,Qt.NoModifier,p2);go()
print('tree',c._organization.children,flush=True)
assert set(c._organization.children[folder])=={ids[0],ids[1]}
# focus/release guard: click right on viewport returns grid, doesn't select other cards 
c.openFolder(folder);c.selectAllCapsules();c.focusTarget(0);go()
selected=c.selectedCapsuleIds[:]
grid=item('targetGrid');QTest.mouseClick(w,Qt.RightButton,Qt.NoModifier,pos(grid));go()

assert c.targetGridVisible and c.selectedCapsuleIds==selected
# Empty space context menu opens without selecting a card after the return guard.
go(lambda: not c.contextGuard.isBlocked())
grid=item('targetGrid')
p=grid.mapToScene(QPointF(grid.width()-20,grid.height()-20))
QTest.mouseClick(w,Qt.RightButton,Qt.NoModifier,QPoint(round(p.x()),round(p.y())));go()
menus=[x for x in w.findChildren(QObject) if x.objectName()=="blankGridMenu" and x.property("opened")]
assert menus, "right-click on empty grid did not open folder menu"
QMetaObject.invokeMethod(menus[0],"close");QTest.qWait(240);go()
# Drag a checked capsule out of a folder via the root breadcrumb.
c.clearCapsuleSelection();c.toggleTargetSelection(0)
source=item('grid-card-'+ids[0]);dest=item('breadcrumb-')
p1=pos(source);p2=pos(dest)
QTest.mousePress(w,Qt.LeftButton,Qt.NoModifier,p1)
for i in range(1,11):
 QTest.mouseMove(w,QPoint(round(p1.x()+(p2.x()-p1.x())*i/10),round(p1.y()+(p2.y()-p1.y())*i/10)),20);QTest.qWait(20)
QTest.mouseRelease(w,Qt.LeftButton,Qt.NoModifier,p2);go()
assert ids[0] in c._organization.children['']
# color dialog
d=w.findChild(QObject,'appearanceDialog');assert d
QMetaObject.invokeMethod(d,'open');go()
print('appearance status',d.property('opened'),d.property('picked'),flush=True)
if os.environ.get('TM_CAPTURE_DIR'):
 w.grabWindow().save(str(Path(os.environ['TM_CAPTURE_DIR'])/'appearance-1.7.png'))
assert d.property('opened')
# QML invoke custom JS with QVariant
assert QMetaObject.invokeMethod(d,'resetColors',Q_ARG('QVariant',1))
go()
print('draft',d.property('draft'),flush=True)
QMetaObject.invokeMethod(d,'accept');go()
assert c.settings['appearance_colors']['selection']=='#ff6d75'
# Exercise actual Qt MP3 source loading, playback request, lock/reveal and clear.
# The audio device may be unavailable in the offscreen test; this asserts
# release and replacement of media source URLs, not audible playback.
audio=root/'src/twisted_mirror/assets/glass-crack.mp3'
audioHost=temp/'audio-bundle.png'
embed_images(host,[audio],audioHost,BuildOptions('standard_text',65536),target_passwords=['media-pass'])
# Actual QML save control, dirty status, shortcut and leave dialog.
assert c.layoutDirty and "Unsaved" in item("layoutSaveStatus").property("text")
button=item("saveTargetLayoutButton");assert button.property("enabled")
QTest.mouseClick(w,Qt.LeftButton,Qt.NoModifier,pos(button));go(lambda:not c.layoutSaving and not c.layoutDirty)
c.renameFolder(folder,"New draft");go(lambda:c.layoutDirty)
QTest.keyClick(w,Qt.Key_S,Qt.ControlModifier);go(lambda:not c.layoutDirty and not c.layoutSaving)
c.renameFolder(folder,"Discard draft");go(lambda:c.layoutDirty)
c.loadHost(QUrl.fromLocalFile(str(audioHost)))
dialog=w.findChild(QObject,"layoutLeaveDialog");go(lambda:dialog.property("opened"))
QTest.mouseClick(w,Qt.LeftButton,Qt.NoModifier,pos(item("layoutLeaveCancel")));go(lambda:not dialog.property("opened"))
assert c.layoutDirty and c._host_path==output
c.loadHost(QUrl.fromLocalFile(str(audioHost)));go(lambda:dialog.property("opened"))
QTest.mouseClick(w,Qt.LeftButton,Qt.NoModifier,pos(item("layoutLeaveDiscard")));go(lambda:c.capsuleCount==1 and not c.busy)
c.unlockCapsule(0,'media-pass');go(lambda:not c.busy and c.currentCapsuleUnlocked)
c.focusInTwistedMirror(0);go(lambda:not c.busy and c.revealedCapsuleCount==1)
player=w.findChild(QObject,'audioPlayer');av=w.findChild(QObject,'audioWindow')
assert player and av
assert av.property('muted'), 'test audio must remain silent'
first=player.property('source').toString();assert first and av.property('visible')
assert av.property('muted')
QMetaObject.invokeMethod(player,'play');QTest.qWait(120)
c.lockCapsule(0);go(lambda:not av.property('visible') and player.property('source').isEmpty())
c.unlockCapsule(0,'media-pass');go(lambda:not c.busy and c.currentCapsuleUnlocked)
c.focusInTwistedMirror(0);go(lambda:not c.busy and c.revealedCapsuleCount==1)
second=player.property('source').toString();assert second and second!=first
assert av.property('muted')
QMetaObject.invokeMethod(player,'play');QTest.qWait(120)
c.clearHost();go(lambda:not av.property('visible') and player.property('source').isEmpty())
print('GUI active OK',flush=True)
w.setVisible(False);w.deleteLater();QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete);app.processEvents()
