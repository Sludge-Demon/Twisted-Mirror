"""Reproduce the documentation screenshots from live Qt, with synthetic fixtures only.

Usage: python capture_reference.py --source /path/to/source --output /path/to/docs
Optional --baseline allows missing 1.8.5 toolbar editor, for testing the harness.
"""
from pathlib import Path
import argparse, math, os, random, struct, subprocess, sys, tempfile, time, wave, zipfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--source", type=Path, required=True)
parser.add_argument("--output", type=Path, required=True)
parser.add_argument("--baseline", action="store_true")
args = parser.parse_args()
source, output = args.source.resolve(), args.output.resolve()
output.mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(source / "src"))
workspace = tempfile.TemporaryDirectory(prefix="tm-docs-")
temp = Path(workspace.name)
for env, dirname in (("XDG_CONFIG_HOME", "config"), ("XDG_CACHE_HOME", "cache"),
                     ("XDG_DATA_HOME", "data"), ("APPDATA", "appdata"), ("LOCALAPPDATA", "localappdata")):
    os.environ[env] = str(temp / dirname)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["QT_QUICK_BACKEND"] = "software"
os.environ["QT_SCALE_FACTOR"] = "1"
os.environ["QT_MEDIA_BACKEND"] = "ffmpeg"
os.environ.setdefault("QT_LOGGING_RULES", "qt.multimedia.*=false")

from PIL import Image, ImageDraw, ImageFont
from PySide6.QtCore import Q_ARG, QCoreApplication, QEvent, QMetaObject, QObject, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine
from PySide6.QtTest import QTest
from twisted_mirror.gui import configure_qt_style
from twisted_mirror.context_guard import install_target_context_filter
from twisted_mirror.media_controller import MediaController
from twisted_mirror.metadata_controller import MetadataController
from twisted_mirror.qt_controller import AppController
from twisted_mirror.operations import embed_images
from twisted_mirror.models import BuildOptions
from twisted_mirror.constants import APP_NAME, APP_VERSION, ORGANIZATION_NAME

def font(size):
    for name in ("DejaVuSans.ttf", "Arial.ttf", "LiberationSans-Regular.ttf"):
        try: return ImageFont.truetype(name, size)
        except OSError: pass
    return ImageFont.load_default()

def landscape(path, variant=0, size=(1000, 680)):
    """Original deterministic geometric mountain illustration."""
    w, h = size
    palette = [
        ((16, 29, 53), (105, 154, 174), (230, 182, 111), (23, 58, 68)),
        ((45, 37, 64), (194, 125, 111), (246, 198, 126), (61, 43, 76)),
        ((20, 45, 37), (121, 160, 113), (224, 222, 147), (24, 70, 60)),
    ][variant % 3]
    a,b,sun,front = palette
    img = Image.new("RGB", size)
    draw = ImageDraw.Draw(img)
    for y in range(h):
        f=y/h
        draw.line((0,y,w,y), fill=tuple(round(x*(1-f)+z*f) for x,z in zip(a,b)))
    rng=random.Random(384+variant)
    cx,cy,r=int(w*.72),int(h*.25),int(h*.12)
    draw.ellipse((cx-r,cy-r,cx+r,cy+r), fill=sun)
    for depth in range(4):
        base=h*(.55+depth*.105)
        col=tuple(round(z*(.50+depth*.15)+x*(.50-depth*.15)) for x,z in zip(b,front))
        pts=[(0,h)]+[(int(i*w/12),int(base-rng.uniform(.01,.19)*h)) for i in range(13)]+[(w,h)]
        draw.polygon(pts,fill=col)
    draw.rectangle((0,int(h*.93),w,h), fill=front)
    draw.text((int(w*.05),int(h*.94)), ["N O R T H   R I D G E","E M B E R   V A L L E Y","M O S S   L A K E"][variant%3],
              fill=(230,235,237),font=font(max(10,int(h*.028))))
    img.save(path)
    return path

assets = temp / "assets"
assets.mkdir()
host = landscape(assets/"North Ridge.png")
chapter = assets/"Field Journal"; chapter.mkdir()
nested = chapter/"Survey Notes"; nested.mkdir()
(chapter/"Empty Station").mkdir()
paths = [
    landscape(assets/"Ember Valley.png",1),
    landscape(assets/"Moss Lake.jpg",2),
    assets/"Expedition Notes.txt",
    assets/"Field Report.pdf",
    assets/"Sample Tone.wav",
    assets/"Ridge Survey.mp4",
    assets/"Survey Kit.zip",
    landscape(chapter/"Trail Map.png",0,(700,480)),
    nested/"Observations.txt",
    landscape(nested/"Hidden Valley.png",1,(700,480)),
]
paths[2].write_text("FIELD JOURNAL — NORTH RIDGE\n\n15 May\nA clear morning above the tree line.\n\nSurvey points\nA. Ridge entrance\nB. Lake shore\nC. Old station\n\nIllustration and all text generated for this example.\n", encoding="utf-8")
page = Image.new("RGB",(800,1050),"#f6f1e7"); d=ImageDraw.Draw(page)
d.text((70,75),"North Ridge Survey",font=font(44),fill="#22394b")
d.text((70,145),"FIELD REPORT  /  SAMPLE DOCUMENT",font=font(23),fill="#4b6773")
d.line((70,200,730,200), fill="#708da1",width=3)
with Image.open(paths[0]) as p: page.paste(p.resize((660,440)),(70,235))
d.multiline_text((70,725),"Site: North Ridge\nConditions: clear, calm\nStatus: survey complete\n\nSynthetic demonstration data only.",font=font(25),fill="#22394b",spacing=12)
page.save(paths[3],"PDF",resolution=110)
with wave.open(str(paths[4]),"wb") as file:
    file.setnchannels(1); file.setsampwidth(2); file.setframerate(16000)
    file.writeframes(b"".join(struct.pack("<h",int(300*math.sin(2*math.pi*400*i/16000))) for i in range(16000*4)))
subprocess.run(["ffmpeg","-v","error","-y","-loop","1","-i",str(paths[0]),"-vf","scale=640:432,format=yuv420p","-t","4","-r","15","-c:v","libx264","-an",str(paths[5])],check=True)
with zipfile.ZipFile(paths[6],"w",zipfile.ZIP_DEFLATED) as z: z.writestr("readme.txt","Synthetic survey fixture.\n")
paths[8].write_text("Observation 01: sunlit ridge.\nObservation 02: clear water.\n",encoding="utf-8")

bundle = assets/"North Ridge Collection.png"
embed_images(host, paths, bundle, BuildOptions("standard_text",65536),target_passwords=[None,None,None,None,None,None,"sample-a","sample-b","sample-b","sample-a"])
configure_qt_style()
app = QGuiApplication([])
app.setApplicationName(APP_NAME); app.setApplicationVersion(APP_VERSION); app.setOrganizationName(ORGANIZATION_NAME)
c=AppController()
c.saveSettings({"layout_save_mode":"manual","master_sound_enabled":False,"audio_muted":True,
                "audio_volume":0,"animation_style":"none","random_animation":False,
                "grid_reveal_interval_ms":0,"focused_revealing":False,"auto_reveal_unencrypted":False,
                "encryption_enabled":True,"window_width":1440,"window_height":900,"split_ratio":0.43})
media=MediaController(); metadata=MetadataController()
engine=QQmlApplicationEngine()
for key,obj in (("controller",c),("mediaController",media),("metadataController",metadata)):
    engine.rootContext().setContextProperty(key,obj)
engine.load(QUrl.fromLocalFile(str(source/"src/twisted_mirror/qml/Main.qml")))
w,=engine.rootObjects()
context_filter=install_target_context_filter(app,w,c.contextGuard)
w.setWidth(1440); w.setHeight(900)

def wait(predicate=lambda:True, timeout=30):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        app.processEvents()
        if predicate(): QTest.qWait(170); return
        QTest.qWait(30)
    raise RuntimeError("Timed out waiting for live Qt UI")

def visual(root):
    yield root
    for child in root.childItems(): yield from visual(child)

def named(name):
    obj=w.findChild(QObject,name)
    assert obj is not None, name
    return obj

def control(text):
    return next(it for it in visual(w.contentItem()) if it.property("text")==text and it.isVisible() and it.property("down") is not None)

def invoke(obj, method):
    assert QMetaObject.invokeMethod(obj,method),method
    wait()

def click(it):
    p=it.mapToScene(QPointF(it.width()/2,it.height()/2))
    QTest.mouseClick(w,Qt.LeftButton,Qt.NoModifier,QPoint(round(p.x()),round(p.y())))
    wait()

def shot(name, window=None):
    QTest.qWait(650); app.processEvents()
    image=(window or w).grabWindow()
    assert not image.isNull() and image.width()>=540, name
    assert image.save(str(output/name),"PNG"),name
    print(name,image.width(),image.height(),flush=True)

def scroll_to(text):
    label=next(it for it in visual(w.contentItem()) if it.isVisible() and it.property("text")==text)
    scroll=named("settingsDialog").property("contentItem")
    flick=scroll.property("contentItem")
    offset=flick.property("contentY")+label.mapToScene(QPointF()).y()-flick.mapToScene(QPointF()).y()
    flick.setProperty("contentY",max(0,min(offset-15,flick.property("contentHeight")-flick.height())))
    wait()

c.loadHost(QUrl.fromLocalFile(str(bundle))); wait(lambda:c.capsuleCount==len(paths) and not c.operationActive)
c.showTargetGrid(); c.clearCapsuleSelection(); wait()
org=c._organization; ids=[x.capsule_id for x in c._capsules]
c.createFolder("Field Journal"); folder=next(t for t in org.folders)
c.openFolder(folder); c.createFolder("Survey Notes")
nested_token=next(t for t in org.folders if t!=folder)
org.move([ids[7]],folder); org.move([ids[8],ids[9]],nested_token); c.openFolder("")
c._emit_target_state(); c.saveLayout(); wait(lambda:not c.operationActive and not c._layout_saving)
c.revealAllUnlocked(); wait(lambda:not c.operationActive and c.revealedCapsuleCount>=6)
c.showTargetGrid(); c.clearCapsuleSelection(); wait()
named("targetGrid").setProperty("contentY",0); wait()
shot(f"grid-{APP_VERSION}.png")
# A second view emphasizes the media categories and checked selection.
c.toggleTargetSelection(2)
c.toggleTargetSelection(4)
wait()
shot(f"mixed-media-grid-{APP_VERSION}.png")
c.clearCapsuleSelection()
wait()
click(named("lockPanelButton")); wait(lambda:w.property("revealPanelOpen"))
shot(f"lock-panel-{APP_VERSION}.png")
QMetaObject.invokeMethod(w,"closeRevealPanel",Q_ARG("QVariant",True)); wait()
# Restore normal interaction defaults for the Settings screenshots while keeping all audio muted.
c.saveSettings({"grid_reveal_interval_ms":c.defaultSettings["grid_reveal_interval_ms"],"focused_revealing":True,"animation_style":"fade","random_animation":True,"layout_save_mode":"smart"}); wait()
click(control("Settings")); settings=named("settingsDialog"); wait(lambda:settings.property("opened"))
scroll_to("INTERFACE"); shot(f"settings-interface-{APP_VERSION}.png")
scroll_to("PRIVACY"); shot(f"settings-privacy-{APP_VERSION}.png")
scroll_to("APPEARANCE"); click(control("Color Schemes…")); appearance=named("appearanceDialog"); wait(lambda:appearance.property("opened"))
shot(f"appearance-{APP_VERSION}.png"); invoke(appearance,"reject")
if w.findChild(QObject,"editToolbarOrderButton") is not None:
    btn=named("editToolbarOrderButton")
    # Toolbar editor may sit below the appearance section; center it in the scroll view.
    if btn.property("text"): scroll_to(btn.property("text"))
    click(btn); toolbar=named("toolbarOrderDialog"); wait(lambda:toolbar.property("opened"))
    shot(f"toolbar-order-{APP_VERSION}.png"); invoke(toolbar,"reject")
elif not args.baseline:
    raise RuntimeError("1.8.5 toolbar editor not found")
invoke(settings,"reject")
# Real independent viewers, showing the actual native Qt controls.
for index, kind, filename in ((2,"text",f"document-viewer-{APP_VERSION}.png"),(4,"audio",f"audio-viewer-{APP_VERSION}.png"),
                              (3,"pdf",f"pdf-viewer-{APP_VERSION}.png"),(5,"video",f"video-viewer-{APP_VERSION}.png")):
    assert QMetaObject.invokeMethod(w,"openIndependentViewer",Q_ARG("QVariant",QUrl.fromLocalFile(str(paths[index]))),
                                    Q_ARG("QVariant",kind),Q_ARG("QVariant",paths[index].name))
    wait(lambda:any(x is not w and x.isVisible() and "Twisted Mirror" in x.title() for x in app.allWindows()))
    viewer=next(x for x in app.allWindows() if x is not w and x.isVisible() and "Twisted Mirror" in x.title())
    if kind=="video":
        player=next((x for x in viewer.findChildren(QObject) if "MediaPlayer" in x.metaObject().className()),None)
        if player is not None:
            # Muted synthetic video, pause after a frame reaches the renderer.
            QMetaObject.invokeMethod(player,"play")
            QTest.qWait(900)
            QMetaObject.invokeMethod(player,"pause")
    shot(filename,viewer)
    viewer.close(); wait(lambda:not viewer.isVisible())
# Stage nested source hierarchy with a clean host, avoiding a left-behind layout draft.
c.loadHost(QUrl.fromLocalFile(str(host))); wait(lambda:not c.operationActive and c.capsuleCount==0)
c.loadTargets([QUrl.fromLocalFile(str(p)) for p in (chapter,paths[0],paths[2],paths[3],paths[4],paths[5],paths[6])])
wait(lambda:c.pendingTreeReady and not c.operationActive)
c.clearCapsuleSelection(); c.showTargetGrid(); wait()
shot(f"pending-folder-import-{APP_VERSION}.png")
rootfolder=next(r for r in c.targetModel._rows if r["sourceKind"]=="folder")
c.openFolder(rootfolder["itemId"]); wait(lambda:c.currentFolderId==rootfolder["itemId"])
shot(f"pending-nested-folder-{APP_VERSION}.png")
w.setVisible(False); w.deleteLater(); QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete); app.processEvents()
print("Screenshot capture complete.",flush=True)
