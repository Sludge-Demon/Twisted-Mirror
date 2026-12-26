from __future__ import annotations

import time

from PIL import Image
from PySide6.QtCore import QCoreApplication, QUrl

from twisted_mirror.models import BuildOptions
from twisted_mirror.operations import embed_images
from twisted_mirror.qt_controller import AppController


def test_stable_drag_snapshot_category_clamp_mixed_and_stale(tmp_path):
    app = QCoreApplication.instance() or QCoreApplication([])
    c = AppController()
    c.saveSettings({"layout_save_mode": "manual", "master_sound_enabled": False,
                    "audio_muted": True, "audio_volume": 0})
    host = tmp_path / "host.png"
    Image.new("RGB", (20, 20), "navy").save(host)
    files = []
    for i in range(5):
        path = tmp_path / f"target{i}.png"
        Image.new("RGB", (10+i, 10), "green").save(path)
        files.append(path)
    bundle = tmp_path / "bundle.png"
    embed_images(host, files, bundle, BuildOptions("standard_text", 65536))
    c.loadHost(QUrl.fromLocalFile(str(bundle)))
    deadline = time.monotonic() + 8
    while c.busy and time.monotonic() < deadline:
        app.processEvents()
        time.sleep(.01)
    assert c.capsuleCount == 5
    c.showTargetGrid()
    c.createFolder("A")
    c.createFolder("B")
    c.createFolder("C")
    org = c._organization
    a, b, d = tuple(org.folders)
    ids = [asset.capsule_id for asset in c._capsules]

    # The folder-first manual model clamps a capsule's insertion to the start
    # of the capsule region when its visual anchor is inside the folder group.
    session = c.beginOrganizationDrag(ids[3])
    preview = c.previewOrganizationDrop(session, b, False, False)
    assert preview["target"] == ids[0] and preview["lineCard"] == ids[0]
    assert c.commitOrganizationDrag(session, b, False, False)
    assert org.children[""] == [a,b,d,ids[3],ids[0],ids[1],ids[2],ids[4]]
    # Session is one transaction, invalid after order/revision changes.
    assert not c.commitOrganizationDrag(session, a, False, False)

    # Folder dragged into the capsule gap clamps to end of folder group.
    session = c.beginOrganizationDrag(a)
    preview = c.previewOrganizationDrop(session, ids[1], True, False)
    assert preview["target"] == ids[3] and preview["lineCard"] == d and preview["after"]
    assert c.commitOrganizationDrag(session, ids[1], True, False)
    assert org.children[""][:3] == [b,d,a]

    # A mixed payload is not a valid single gap, but is a legal INTO drop.
    c.clearCapsuleSelection()
    c.toggleFolderSelection(a)
    c.toggleTargetSelection(0)
    session = c.beginOrganizationDrag(a)
    assert set(session["items"]) == {a,ids[0]}
    assert not c.previewOrganizationDrop(session, ids[4], True, False)
    assert not c.commitOrganizationDrag(session, ids[4], True, False)
    assert not c.previewOrganizationDrop(session, a, False, True)  # self-cycle
    assert c.previewOrganizationDrop(session, b, False, True)["into"]
    assert c.commitOrganizationDrag(session,b,False,True)
    assert org.children[b] == [a,ids[0]]

    # A sorted view allows moving into a folder, never manual insertion.
    c.clearCapsuleSelection()
    c.setGridSort("name")
    session = c.beginOrganizationDrag(ids[4])
    assert not c.previewOrganizationDrop(session, ids[1], False, False)
    assert c.previewOrganizationDrop(session,d,False,True)["into"]
    assert not c.previewOrganizationDrop(session,"unknown",False,True)
    c.openFolder(d)
    assert not c.organizationDragValid(session)
    assert not c.commitOrganizationDrag(session,b,False,True)
    c._layout_autosave_timer.stop()
