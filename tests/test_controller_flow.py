from __future__ import annotations

import time
import wave
import zipfile
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QCoreApplication, QUrl

from twisted_mirror.capsule import decode_capsule, inspect_capsules
from twisted_mirror.models import BuildOptions
from twisted_mirror.errors import TwistedMirrorError
from twisted_mirror.operations import embed_images
from twisted_mirror.qt_controller import AppController
from twisted_mirror.settings import AppSettings


@pytest.fixture(autouse=True)
def stop_controller_autosaves_at_test_end(monkeypatch):
    """Do not let earlier tests' idle timers perform writes in later tests."""
    controllers=[]
    original_init=AppController.__init__
    def tracked_init(self,*args,**kwargs):
        original_init(self,*args,**kwargs)
        controllers.append(self)
    monkeypatch.setattr(AppController,"__init__",tracked_init)
    yield
    for controller in controllers:
        controller._layout_autosave_timer.stop()



def _wait(application: QCoreApplication, predicate, timeout: float = 8.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        application.processEvents()
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Timed out waiting for the controller operation.")


def test_external_open_uses_one_archive_copy_and_preserves_extraction(tmp_path, monkeypatch):
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    opened = []
    monkeypatch.setattr(controller, "_launch_external", opened.append)
    host = tmp_path / "host.webp"
    first = tmp_path / "first.zip"
    second = tmp_path / "second.zip"
    source = tmp_path / "host-twm-2.webp"
    Image.new("RGB",(20,20),"red").save(host)
    for path in (first,second):
        with zipfile.ZipFile(path,"w") as archive:
            archive.writestr("data.txt",path.name)
    embed_images(host,[first,second],source,BuildOptions("standard_text",65536))
    controller.loadHost(QUrl.fromLocalFile(str(source)))
    _wait(application,lambda: controller.hasCapsule and not controller.busy)
    controller.selectAllCapsules()
    controller.openCapsuleExternal(1)
    _wait(application,lambda: len(opened)==1 and not controller.busy)
    assert opened[0].name=="second.zip"
    assert opened[0].read_bytes()==second.read_bytes()
    assert controller.selectedCapsuleCount==2
    opened[0].write_bytes(b"changed by another app")
    destination=tmp_path/"extracted"
    destination.mkdir()
    controller.extractAllToFolder(QUrl.fromLocalFile(str(destination)))
    _wait(application,lambda: (destination/"second.zip").exists() and not controller.busy)
    assert (destination/"second.zip").read_bytes()==second.read_bytes()


@pytest.mark.parametrize(
    ("profile", "password"),
    [("standard_text", ""), ("private_text", "capsule-test-password")],
)
def test_controller_embed_reveal_and_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str, password: str
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    controller.saveSettings(
        AppSettings(
            profile=profile,
            chunk_text_bytes=64 * 1024,
            encryption_enabled=bool(password),
            animation_duration_ms=0,
        ).as_dict()
    )

    host = tmp_path / "host.png"
    target = tmp_path / "target.webp"
    embedded = tmp_path / "host_twisted.png"
    cleaned = tmp_path / "host_clean.png"
    Image.new("RGBA", (52, 37), (25, 40, 70, 255)).save(host)
    Image.new("RGB", (31, 43), (210, 90, 125)).save(target, format="WEBP")
    original_host = host.read_bytes()
    original_target = target.read_bytes()

    controller.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(application, lambda: controller.hasHost and not controller.busy)
    controller.loadTarget(QUrl.fromLocalFile(str(target)))
    _wait(application, lambda: controller.hasTarget and not controller.busy)

    controller.embed(
        QUrl.fromLocalFile(str(embedded)), password, password
    )
    _wait(
        application,
        lambda: embedded.exists() and controller.hasCapsule and not controller.busy,
    )
    assert controller.capsuleStatus == "unlocked"

    controller.reveal(password)
    _wait(
        application,
        lambda: controller.targetTitle.startswith("REVEALED") and not controller.busy,
    )
    revealed = Path(QUrl(controller.targetSource).toLocalFile())
    assert revealed.read_bytes() == original_target

    controller.remove(QUrl.fromLocalFile(str(cleaned)))
    _wait(application, lambda: cleaned.exists() and not controller.busy)
    assert cleaned.read_bytes() == original_host


def test_controller_multi_target_navigation_and_selective_remove(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    controller.saveSettings(
        AppSettings(chunk_text_bytes=64 * 1024, animation_duration_ms=0).as_dict()
    )
    host = tmp_path / "gallery.png"
    first = tmp_path / "first.png"
    second = tmp_path / "second.webp"
    embedded = tmp_path / "gallery-twm-2.png"
    one_left = tmp_path / "gallery-twm.png"
    Image.new("RGB", (50, 40), "midnightblue").save(host)
    Image.new("RGB", (22, 31), "tomato").save(first)
    Image.new("RGB", (34, 19), "seagreen").save(second, format="WEBP")

    controller.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(application, lambda: controller.hasHost and not controller.busy)
    controller.loadTargets(
        [QUrl.fromLocalFile(str(first)), QUrl.fromLocalFile(str(second))]
    )
    _wait(application, lambda: controller.targetCount == 2 and not controller.busy)
    controller.embed(QUrl.fromLocalFile(str(embedded)), "", "", False)
    _wait(
        application,
        lambda: embedded.exists() and controller.capsuleCount == 2 and not controller.busy,
    )
    assert controller.canNavigateTarget
    before = controller.targetIndex
    controller.nextTarget()
    assert controller.targetIndex != before

    inspections = inspect_capsules(embedded, max_payload_bytes=32 * 1024 * 1024)
    controller.removeCapsule(0, QUrl.fromLocalFile(str(one_left)), False)
    _wait(
        application,
        lambda: one_left.exists() and controller.capsuleCount == 1 and not controller.busy,
    )
    remaining = inspect_capsules(one_left, max_payload_bytes=32 * 1024 * 1024)
    assert len(remaining) == 1
    assert remaining[0].capsule_id == inspections[1].capsule_id


def test_target_upload_appends_and_clear_is_item_scoped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    Image.new("RGB", (20, 20), "royalblue").save(first)
    Image.new("RGB", (22, 18), "goldenrod").save(second)

    controller.loadTarget(QUrl.fromLocalFile(str(first)))
    _wait(application, lambda: controller.targetCount == 1 and not controller.busy)
    controller.loadTarget(QUrl.fromLocalFile(str(second)))
    _wait(application, lambda: controller.targetCount == 2 and not controller.busy)
    assert controller.targetGridVisible
    assert controller.targetIndex == 1

    controller.clearTarget()
    assert controller.targetCount == 1
    assert "first.png" in controller.targetTitle
    controller.clearAllTargets()
    assert controller.targetCount == 0
    assert not controller.hasTarget


def test_mixed_password_reveal_reuses_session_credentials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    controller.saveSettings(
        AppSettings(
            profile="private_text",
            chunk_text_bytes=64 * 1024,
            encryption_enabled=True,
            animation_duration_ms=0,
            reveal_with_unlocks=False,
        ).as_dict()
    )
    host = tmp_path / "host.png"
    targets = [tmp_path / f"target-{index}.png" for index in range(1, 4)]
    embedded = tmp_path / "host-twm-3.png"
    extracted = tmp_path / "extracted"
    extracted.mkdir()
    Image.new("RGB", (48, 32), "slateblue").save(host)
    for index, target in enumerate(targets):
        Image.new("RGB", (20 + index, 24), (50 + index * 50, 80, 130)).save(target)

    controller.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(application, lambda: controller.hasHost and not controller.busy)
    controller.loadTargets([QUrl.fromLocalFile(str(path)) for path in targets])
    _wait(application, lambda: controller.targetCount == 3 and not controller.busy)
    controller.assignTargetPassword(0, "shared-pass", "shared-pass", "current")
    controller.assignTargetPassword(1, "shared-pass", "shared-pass", "current")
    controller.assignTargetPassword(2, "other-pass", "other-pass", "current")
    controller.embed(QUrl.fromLocalFile(str(embedded)), "", "", False)
    _wait(
        application,
        lambda: embedded.exists() and controller.capsuleCount == 3 and not controller.busy,
        timeout=35.0,
    )

    # Embedding restores the new slots as unlocked, but lazy loading does not
    # decode every target merely to display the Grid.
    assert controller.revealedCapsuleCount == 0
    assert controller.unlockedCapsuleCount == 3
    controller.lockCapsule(0)
    controller.lockCapsule(2)
    assert controller.lockedCapsuleCount == 3

    # Per-card reveal is exact: a password for a different slot is not fanned
    # out across the library.
    controller.showTargetGrid()
    controller.toggleTargetSelection(2)
    assert controller.selectedCapsuleCount == 2
    controller.revealFromSidebar(2, "shared-pass")
    _wait(
        application,
        lambda: not controller.busy,
        timeout=25.0,
    )
    assert controller.revealedCapsuleCount == 0

    # Unlocking one member caches its slot key. The sibling with the same
    # password becomes immediately accessible without another Argon2 run.
    controller.unlockCapsule(0, "shared-pass")
    _wait(
        application,
        lambda: controller.unlockedCapsuleCount == 2 and not controller.busy,
        timeout=25.0,
    )
    assert controller.revealedCapsuleCount == 0
    controller.revealCapsuleAt(0)
    _wait(
        application,
        lambda: controller.revealedCapsuleCount == 1 and not controller.busy,
        timeout=15.0,
    )
    assert controller.targetIndex == 0
    assert controller.selectedCapsuleCount == 1
    assert controller.selectedCapsuleIds == [controller._capsules[2].capsule_id]
    assert controller.lockedCapsuleCount == 1
    assert controller.capsuleStatus == "unlocked"

    # No second password is supplied: extraction uses the in-session credential.
    controller.extractCapsuleToFolder(0, QUrl.fromLocalFile(str(extracted)), "")
    _wait(
        application,
        lambda: (extracted / targets[0].name).exists() and not controller.busy,
        timeout=15.0,
    )
    assert (extracted / targets[0].name).read_bytes() == targets[0].read_bytes()

    controller.clearTarget()
    assert controller.revealedCapsuleCount == 0
    controller.clearAllTargets()
    assert controller.revealedCapsuleCount == 0


def test_grid_selection_extracts_and_removes_only_selected_capsules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    controller.saveSettings(
        AppSettings(chunk_text_bytes=64 * 1024, animation_duration_ms=0).as_dict()
    )
    host = tmp_path / "host.png"
    targets = [tmp_path / f"target-{index}.png" for index in range(1, 4)]
    embedded = tmp_path / "host-twm-3.png"
    extracted = tmp_path / "extracted"
    extracted.mkdir()
    Image.new("RGB", (44, 34), "black").save(host)
    for index, target in enumerate(targets):
        Image.new("RGB", (18 + index, 23), (90, 50 + index * 45, 140)).save(target)

    controller.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(application, lambda: controller.hasHost and not controller.busy)
    controller.loadTargets([QUrl.fromLocalFile(str(path)) for path in targets])
    _wait(application, lambda: controller.targetCount == 3 and not controller.busy)
    controller.embed(QUrl.fromLocalFile(str(embedded)), "", "", False)
    _wait(
        application,
        lambda: embedded.exists() and controller.capsuleCount == 3 and not controller.busy,
    )

    controller.showTargetGrid()
    controller.toggleTargetSelection(2)
    assert controller.targetGridVisible
    assert controller.selectedCapsuleCount == 2

    controller.extractSelectedToFolder(QUrl.fromLocalFile(str(extracted)))
    _wait(
        application,
        lambda: (extracted / targets[0].name).exists()
        and (extracted / targets[2].name).exists()
        and not controller.busy,
    )
    assert not (extracted / targets[1].name).exists()

    remaining = tmp_path / "host-twm.png"
    controller.removeSelectedCapsules(QUrl.fromLocalFile(str(remaining)))
    _wait(
        application,
        lambda: remaining.exists() and controller.capsuleCount == 1 and not controller.busy,
    )
    inspections = inspect_capsules(remaining, max_payload_bytes=32 * 1024 * 1024)
    assert len(inspections) == 1
    assert inspections[0].manifest["target"]["name"] == targets[1].name


def test_embedding_uses_partial_password_assignments_dynamically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    controller.saveSettings(
        AppSettings(
            profile="private_text",
            chunk_text_bytes=64 * 1024,
            encryption_enabled=True,
            hide_encrypted_details=True,
            animation_duration_ms=0,
        ).as_dict()
    )
    host = tmp_path / "host.png"
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    output = tmp_path / "host-twm-2.png"
    Image.new("RGB", (40, 30), "navy").save(host)
    Image.new("RGB", (18, 22), "coral").save(first)
    Image.new("RGB", (19, 23), "teal").save(second)
    controller.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(application, lambda: controller.hasHost and not controller.busy)
    controller.loadTargets(
        [QUrl.fromLocalFile(str(first)), QUrl.fromLocalFile(str(second))]
    )
    _wait(application, lambda: controller.targetCount == 2 and not controller.busy)
    controller.assignTargetPassword(0, "only-first", "only-first", "current")

    # The privacy toggle is a convenience default, not authority to erase an
    # explicit per-target assignment.
    settings = controller.settings
    settings["encryption_enabled"] = False
    controller.saveSettings(settings)
    controller.embed(QUrl.fromLocalFile(str(output)), "", "", False)
    _wait(application, lambda: output.exists() and not controller.busy, timeout=25.0)
    inspections = inspect_capsules(output, max_payload_bytes=32 * 1024 * 1024)
    assert [item.encrypted for item in inspections] == [True, False]


def test_rewrite_original_removes_in_place_and_preserves_remaining_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    host = tmp_path / "host.png"
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    embedded = tmp_path / "host-twm-2.png"
    Image.new("RGB", (40, 30), "navy").save(host)
    Image.new("RGB", (18, 22), "coral").save(first)
    Image.new("RGB", (19, 23), "teal").save(second)
    controller.saveSettings(
        AppSettings(
            profile="private_text",
            chunk_text_bytes=64 * 1024,
            encryption_enabled=True,
            animation_duration_ms=0,
        ).as_dict()
    )
    controller.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(application, lambda: controller.hasHost and not controller.busy)
    controller.loadTargets(
        [QUrl.fromLocalFile(str(first)), QUrl.fromLocalFile(str(second))]
    )
    _wait(application, lambda: controller.targetCount == 2 and not controller.busy)
    controller.assignTargetPassword(0, "first-pass", "first-pass", "current")
    controller.assignTargetPassword(1, "second-pass", "second-pass", "current")
    controller.embed(QUrl.fromLocalFile(str(embedded)), "", "", False)
    _wait(
        application,
        lambda: embedded.exists() and controller.capsuleCount == 2 and not controller.busy,
    )
    controller.saveSettings(
        AppSettings(
            profile="private_text",
            chunk_text_bytes=64 * 1024,
            encryption_enabled=True,
            animation_duration_ms=0,
            rewrite_original_on_removal=True,
        ).as_dict()
    )
    controller.selectCapsule(0)
    controller.removeSelectedCapsules(QUrl())
    _wait(application, lambda: controller.capsuleCount == 1 and not controller.busy)
    renamed = tmp_path / "host-twm.png"
    assert Path(QUrl(controller.hostFileUrl).toLocalFile()) == renamed
    assert renamed.exists()
    assert not embedded.exists()
    assert len(inspect_capsules(renamed, max_payload_bytes=32 * 1024 * 1024)) == 1
    assert controller.revealedCapsuleCount == 0
    assert controller.unlockedCapsuleCount == 1


def test_clear_host_also_clears_pending_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    host = tmp_path / "host.png"
    target = tmp_path / "target.png"
    Image.new("RGB", (30, 30), "gray").save(host)
    Image.new("RGB", (20, 20), "white").save(target)
    controller.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(application, lambda: controller.hasHost and not controller.busy)
    controller.loadTarget(QUrl.fromLocalFile(str(target)))
    _wait(application, lambda: controller.hasTarget and not controller.busy)
    controller.clearHost()
    assert not controller.hasHost
    assert not controller.hasTarget
    assert controller.targetCount == 0


def test_completed_embed_clears_pending_stack_before_later_append(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    controller.saveSettings(
        AppSettings(chunk_text_bytes=64 * 1024, animation_duration_ms=0).as_dict()
    )
    host = tmp_path / "host.png"
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    one = tmp_path / "host-twm.png"
    two = tmp_path / "host-twm-2.png"
    Image.new("RGB", (42, 32), "black").save(host)
    Image.new("RGB", (20, 21), "red").save(first)
    Image.new("RGB", (22, 23), "green").save(second)

    controller.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(application, lambda: controller.hasHost and not controller.busy)
    controller.loadTarget(QUrl.fromLocalFile(str(first)))
    _wait(application, lambda: controller.hasTarget and not controller.busy)
    controller.embed(QUrl.fromLocalFile(str(one)), "", "", False)
    _wait(application, lambda: controller.capsuleCount == 1 and not controller.busy)
    assert not controller.hasTarget

    controller.loadTarget(QUrl.fromLocalFile(str(second)))
    _wait(application, lambda: controller.hasTarget and not controller.busy)
    assert controller.targetCount == 1
    controller.embed(QUrl.fromLocalFile(str(two)), "", "", True)
    _wait(application, lambda: controller.capsuleCount == 2 and not controller.busy)
    names = [
        item.manifest["target"]["name"]
        for item in inspect_capsules(two, max_payload_bytes=32 * 1024 * 1024)
    ]
    assert names == [first.name, second.name]


def test_all_password_scope_preserves_this_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    controller.saveSettings(
        AppSettings(
            profile="private_text",
            chunk_text_bytes=64 * 1024,
            encryption_enabled=True,
            animation_duration_ms=0,
        ).as_dict()
    )
    host = tmp_path / "host.png"
    first = tmp_path / "first.png"
    second = tmp_path / "second.png"
    embedded = tmp_path / "host-twm-2.png"
    Image.new("RGB", (40, 30), "navy").save(host)
    Image.new("RGB", (18, 19), "gold").save(first)
    Image.new("RGB", (20, 21), "purple").save(second)

    controller.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(application, lambda: controller.hasHost and not controller.busy)
    controller.loadTargets(
        [QUrl.fromLocalFile(str(first)), QUrl.fromLocalFile(str(second))]
    )
    _wait(application, lambda: controller.targetCount == 2 and not controller.busy)
    controller.assignTargetPassword(0, "bulk-one", "bulk-one", "all")
    controller.assignTargetPassword(0, "private-one", "private-one", "current")
    controller.assignTargetPassword(1, "bulk-two", "bulk-two", "all")
    controller.embed(QUrl.fromLocalFile(str(embedded)), "", "", False)
    _wait(
        application,
        lambda: embedded.exists() and controller.capsuleCount == 2 and not controller.busy,
        timeout=25.0,
    )
    inspections = inspect_capsules(embedded, max_payload_bytes=32 * 1024 * 1024)
    assert decode_capsule(
        embedded,
        password="private-one",
        capsule_id=inspections[0].capsule_id,
        max_target_bytes=32 * 1024 * 1024,
    ).data == first.read_bytes()
    assert decode_capsule(
        embedded,
        password="bulk-two",
        capsule_id=inspections[1].capsule_id,
        max_target_bytes=32 * 1024 * 1024,
    ).data == second.read_bytes()


def test_grid_selection_can_receive_one_embedding_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    controller.saveSettings(
        AppSettings(
            profile="private_text",
            chunk_text_bytes=64 * 1024,
            encryption_enabled=True,
            animation_duration_ms=0,
        ).as_dict()
    )
    host = tmp_path / "host.png"
    targets = [tmp_path / "first.png", tmp_path / "second.png"]
    embedded = tmp_path / "host-twm-2.png"
    Image.new("RGB", (40, 30), "navy").save(host)
    Image.new("RGB", (18, 19), "gold").save(targets[0])
    Image.new("RGB", (20, 21), "purple").save(targets[1])

    controller.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(application, lambda: controller.hasHost and not controller.busy)
    controller.loadTargets([QUrl.fromLocalFile(str(path)) for path in targets])
    _wait(application, lambda: controller.targetCount == 2 and not controller.busy)
    assert controller.selectedPendingTargetCount == 1

    controller.showTargetGrid()
    controller.toggleTargetSelection(1)
    assert controller.targetGridVisible
    assert controller.selectedPendingTargetCount == 2
    controller.assignTargetPassword(1, "group-pass", "group-pass", "selection")
    controller.embed(QUrl.fromLocalFile(str(embedded)), "", "", False)
    _wait(
        application,
        lambda: embedded.exists() and controller.capsuleCount == 2 and not controller.busy,
        timeout=25.0,
    )

    inspections = inspect_capsules(embedded, max_payload_bytes=32 * 1024 * 1024)
    for target, inspection in zip(targets, inspections, strict=True):
        assert decode_capsule(
            embedded,
            password="group-pass",
            capsule_id=inspection.capsule_id,
            max_target_bytes=32 * 1024 * 1024,
        ).data == target.read_bytes()


def test_shift_range_and_focus_preserve_grid_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    targets = [tmp_path / f"target-{item}.png" for item in range(3)]
    for item, path in enumerate(targets):
        Image.new("RGB", (12 + item, 13 + item), (item * 40, 80, 120)).save(path)
    controller.loadTargets([QUrl.fromLocalFile(str(path)) for path in targets])
    _wait(application, lambda: controller.targetCount == 3 and not controller.busy)
    controller.focusTarget(0)
    controller.showTargetGrid()
    controller.selectTargetRange(2, False)
    assert controller.selectedPendingTargetCount == 3
    controller.focusTarget(1)
    assert controller.selectedPendingTargetCount == 3
    controller.showTargetGrid()
    assert controller.selectedPendingTargetCount == 3


def test_reveal_all_can_be_interrupted_between_items(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    controller.saveSettings(
        AppSettings(
            chunk_text_bytes=64 * 1024,
            animation_duration_ms=0,
            gradual_reveal=True,
            grid_reveal_interval_ms=5000,
            auto_reveal_unencrypted=False,
        ).as_dict()
    )
    host = tmp_path / "host.png"
    targets = [tmp_path / "first.png", tmp_path / "second.png"]
    embedded = tmp_path / "host-twm-2.png"
    Image.new("RGB", (40, 30), "navy").save(host)
    Image.new("RGB", (18, 19), "gold").save(targets[0])
    Image.new("RGB", (20, 21), "purple").save(targets[1])
    controller.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(application, lambda: controller.hasHost and not controller.busy)
    controller.loadTargets([QUrl.fromLocalFile(str(path)) for path in targets])
    _wait(application, lambda: controller.targetCount == 2 and not controller.busy)
    controller.embed(QUrl.fromLocalFile(str(embedded)), "", "", False)
    _wait(application, lambda: controller.capsuleCount == 2 and not controller.busy)
    controller.revealAllUnlocked()
    _wait(
        application,
        lambda: controller.revealedCapsuleCount == 1
        and controller.revealProcessActive
        and not controller.busy,
    )
    controller.interruptRevealProcess()
    assert controller.revealProcessActive is False
    assert controller.revealedCapsuleCount == 1


def test_controller_handles_mixed_text_and_audio_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    application = QCoreApplication.instance() or QCoreApplication([])
    controller = AppController()
    controller.saveSettings(
        AppSettings(chunk_text_bytes=64 * 1024, animation_duration_ms=0).as_dict()
    )
    host = tmp_path / "host.png"
    text = tmp_path / "notes.txt"
    audio = tmp_path / "tone.wav"
    embedded = tmp_path / "host-twm-2.png"
    Image.new("RGB", (42, 32), "navy").save(host)
    text.write_text("A reflected document.\n", encoding="utf-8")
    with wave.open(str(audio), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(8_000)
        stream.writeframes(b"\x00\x00" * 800)

    controller.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(application, lambda: controller.hasHost and not controller.busy)
    controller.loadTargets(
        [QUrl.fromLocalFile(str(text)), QUrl.fromLocalFile(str(audio))]
    )
    _wait(application, lambda: controller.targetCount == 2 and not controller.busy)
    assert controller.currentTargetKind == "text"
    assert "utf-8" in controller.targetDetails
    assert "2 pending targets" in controller.summaryText
    assert "Type: Text" in controller.summaryText
    controller.focusTarget(1)
    assert controller.currentTargetKind == "audio"
    assert "WAVE" in controller.targetDetails
    assert "Type: Audio" in controller.summaryText

    controller.embed(QUrl.fromLocalFile(str(embedded)), "", "", False)
    _wait(
        application,
        lambda: embedded.exists() and controller.capsuleCount == 2 and not controller.busy,
    )
    inspections = inspect_capsules(embedded, max_payload_bytes=32 * 1024 * 1024)
    assert [item.manifest["target"]["kind"] for item in inspections] == [
        "text",
        "audio",
    ]
    controller.selectCapsule(0)
    assert controller.currentTargetKind == "text"
    controller.revealCapsuleAt(0)
    _wait(application, lambda: controller.revealedCapsuleCount == 1 and not controller.busy)
    assert Path(QUrl(controller.targetSource).toLocalFile()).read_bytes() == text.read_bytes()
    assert "VIEW, EXTRACT, VERIFY, REMOVE" in controller.summaryText


def _make_17_host(tmp_path, controller, application, passwords):
    host=tmp_path/"plain.png"; Image.new("RGB",(32,32),"navy").save(host)
    targets=[]
    for i in range(len(passwords)):
        target=tmp_path/f"image{i}.png"; Image.new("RGB",(22+i,20), (i*40,90,120)).save(target);targets.append(target)
    embedded=tmp_path/"bundle.png"
    embed_images(host,targets,embedded,BuildOptions("standard_text",65536),target_passwords=passwords)
    controller.loadHost(QUrl.fromLocalFile(str(embedded)))
    _wait(application,lambda: controller.capsuleCount == len(passwords) and not controller.busy)
    return host,targets,embedded


def test_17_selection_password_and_shared_ripple(tmp_path,monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"reveal_with_unlocks":False})
    _,_,_=_make_17_host(tmp_path,c,app,["same","same","other",None])
    c.clearCapsuleSelection();c.toggleTargetSelection(0);c.toggleTargetSelection(2)
    assert c.selectionPasswordMode=="multiple" and c.actionLockedCount==2
    c.unlockCapsule(0,"same")
    _wait(app,lambda:not c.busy)
    assert c.selectedCapsuleIds==[c._capsules[2].capsule_id] and c.selectionPasswordMode=="password"
    c.unlockSelection("wrong")
    _wait(app,lambda:not c.busy)
    assert c.selectedCapsuleCount==1 and c.actionLockedCount==1
    c.unlockSelection("other")
    _wait(app,lambda:not c.busy)
    assert not c.selectedCapsuleIds and c.protectedUnlockedCount==3
    c.toggleTargetSelection(0)
    assert c.lockRippleCount==1
    c.toggleTargetSelection(2);c.lockSelectedCapsules()
    assert c.lockedCapsuleCount==3 and c._capsule_accessible(c._capsules[3])
    c.revealCapsuleAt(3);_wait(app,lambda:not c.operationActive)
    assert c.revealedCapsuleCount==1
    c.lockAllCapsules(); assert c.revealedCapsuleCount==1
    c.hideAllCapsules(); assert c.revealedCapsuleCount==0


def test_17_windows_handle_retry_and_fresh_reveal(tmp_path,monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"reveal_with_unlocks":False})
    host=tmp_path/"host.png";Image.new("RGB",(22,22),"navy").save(host)
    audio=tmp_path/"tone.wav"
    with wave.open(str(audio),"wb") as w:
        w.setnchannels(1);w.setsampwidth(2);w.setframerate(8000);w.writeframes(b"\0\0"*800)
    embedded=tmp_path/"embedded.png"
    embed_images(host,[audio],embedded,BuildOptions("standard_text",65536),target_passwords=["pw"])
    c.loadHost(QUrl.fromLocalFile(str(embedded)));_wait(app,lambda:c.hasCapsule and not c.busy)
    c.unlockCapsule(0,"pw");_wait(app,lambda:not c.busy)
    c.revealCapsuleAt(0);_wait(app,lambda:not c.operationActive)
    cid=c._capsules[0].capsule_id; old=c._revealed[cid]
    invalidated=[];c.previewInvalidated.connect(invalidated.append)
    unlink=Path.unlink
    def held(path,*args,**kwargs):
        if path==old:raise PermissionError(32,"simulated Windows open handle",str(path))
        return unlink(path,*args,**kwargs)
    with monkeypatch.context() as m:
        m.setattr(Path,"unlink",held)
        c.lockCapsule(0)
        assert old in c._retired_paths and old.exists() and old.as_uri() in invalidated
        c.unlockCapsule(0,"pw");_wait(app,lambda:not c.busy)
        c.revealCapsuleAt(0);_wait(app,lambda:not c.operationActive)
        assert c._revealed[cid]!=old and c._revealed[cid].read_bytes()==audio.read_bytes()
    c._retry_retired_files()
    assert not old.exists()
    c.hideAllCapsules()
    assert c.currentCapsuleUnlocked
    c.clearHost()
    assert not c.hasHost


def test_17_folder_model_duplicate_and_popouts(tmp_path,monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();_,targets,host=_make_17_host(tmp_path,c,app,[None,"pw",None])
    original=host.read_bytes();ids=[x.capsule_id for x in c._capsules]
    c.showTargetGrid();c.createFolder("Chapter 1")
    folder=next(iter(c._organization.folders))
    c.clearCapsuleSelection();c.toggleTargetSelection(0);c.toggleTargetSelection(2)
    c.copyLayoutSelection(True);c.openFolder(folder);c.pasteLayoutSelection()
    assert c._visible_capsule_ids()==[ids[0],ids[2]]
    _assert_only_layout_changed(host,original,tmp_path)
    c.layoutHistory(False);assert c._visible_capsule_ids()==[]
    c.layoutHistory(True);assert c._visible_capsule_ids()==[ids[0],ids[2]]
    c.selectAllCapsules();assert c.selectedCapsuleCount==2
    c.openFolder("");assert c._visible_capsule_ids()==[ids[1]]
    c.openFolder(folder);c.selectAllCapsules()
    chosen=c.selectedCapsuleIds[:]; popouts=[];c.popoutRequested.connect(lambda *x:popouts.append(x))
    c.focusInTwistedMirror(0);_wait(app,lambda:len(popouts)==1 and not c.busy)
    assert c.selectedCapsuleIds==chosen and c.targetGridVisible
    assert Path(QUrl(popouts[0][0]).toLocalFile()).read_bytes()==targets[0].read_bytes()
    opened=[];monkeypatch.setattr(c,"_launch_external",opened.append)
    c.openSelectionExternal(0);_wait(app,lambda:len(opened)==2 and not c.busy)
    assert c.selectedCapsuleIds==chosen and c.targetGridVisible
    assert [p.read_bytes() for p in opened]==[targets[0].read_bytes(),targets[2].read_bytes()]
    opened[0].write_bytes(b"changed by another app")
    assert c._revealed[ids[0]].read_bytes()==targets[0].read_bytes()
    c.copyLayoutSelection(False);assert c.pasteLayoutSelection()=="copy"
    c.duplicateInHost("","")
    _wait(app,lambda:c.capsuleCount==5 and not c.busy)
    assert host.read_bytes()!=original and not (tmp_path/"copy.png").exists()
    new_ids=set(c.selectedCapsuleIds)
    assert len(new_ids)==2 and not new_ids.intersection(ids)
    assert new_ids.issubset(c._organization.children[folder])
    assert c._organization.descendants(folder)[:2]==[ids[0],ids[2]]


def test_17_protected_duplicate_requires_new_password(tmp_path,monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"reveal_with_unlocks":False});_,targets,host=_make_17_host(tmp_path,c,app,["old-pass",None])
    original=host.read_bytes()
    c.unlockCapsule(0,"old-pass");_wait(app,lambda:not c.busy and c.protectedUnlockedCount==1)
    c.selectAllCapsules();c.copyLayoutSelection(False)
    output=tmp_path/"protected-copy.png"
    c.duplicateInHost("","")
    assert not output.exists() and host.read_bytes()==original
    c.duplicateInHost("new-pass","new-pass")
    _wait(app,lambda:c.capsuleCount==4 and not c.busy)
    assert host.read_bytes()!=original and not output.exists()
    new=[i for i in c._capsules if i.capsule_id in c.selectedCapsuleIds]
    assert len(new)==2 and sum(x.encrypted for x in new)==1
    protected=next(x for x in new if x.encrypted)
    assert decode_capsule(host,password="new-pass",capsule_id=protected.capsule_id,max_target_bytes=32*1024*1024).data==targets[0].read_bytes()
    with pytest.raises(TwistedMirrorError):decode_capsule(host,password="old-pass",capsule_id=protected.capsule_id,max_target_bytes=32*1024*1024)

def test_18_unified_clusters_no_selection_or_reveal(tmp_path,monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"reveal_with_unlocks":False});_,_,host=_make_17_host(tmp_path,c,app,["same","same","other",None])
    c.clearCapsuleSelection()
    groups=c.passwordClusters;assert len(groups)==2 and len(groups[0]["members"])==2
    c.unlockCluster(groups[1]["capsule_id"],"same");_wait(app,lambda:not c.busy)
    assert c.lockedCapsuleCount==3
    c.toggleTargetSelection(0);c.toggleTargetSelection(3)
    current=c.capsuleIndex
    c.unlockMatching("same");_wait(app,lambda:not c.busy)
    assert c.lockedCapsuleCount==1 and c.selectedCapsuleIds==[c._capsules[3].capsule_id]
    assert c.capsuleIndex==current and c.revealedCapsuleCount==0
    assert not c.passwordClusters[0]["locked"] and c.passwordClusters[1]["locked"]
    c.clearCapsuleSelection();c.unlockMatching("other");_wait(app,lambda:not c.busy)
    assert c.lockedCapsuleCount==0 and c.revealedCapsuleCount==0 and not c.selectedCapsuleIds
    c.lockAllCapsules();assert c.lockedCapsuleCount==3

def test_18_folder_select_extract_copy_sort(tmp_path,monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();_,targets,host=_make_17_host(tmp_path,c,app,[None,None,None])
    original=host.read_bytes();ids=[x.capsule_id for x in c._capsules]
    c.showTargetGrid();c.createFolder("Chapter");org=c._organization;a=next(iter(org.folders))
    c.openFolder(a);c.createFolder("Sub")
    b=next(t for t in org.folders if t!=a)
    org.move([ids[0]],a);org.move([ids[1]],b)
    c.setGridSort("name");c.openFolder(b);assert c.gridSort=="manual"
    c.setGridSort("type");c.openFolder(a);assert c.gridSort=="name"
    c.openFolder("");assert c.gridSort=="manual"
    c.toggleFolderSelection(a);assert set(c.selectedCapsuleIds)==set(ids[:2])
    c.toggleTargetSelection(0)
    row=next(r for r in c._target_model._rows if r["itemId"]==a)
    assert row["partiallySelected"] and not row["selected"]
    c.toggleFolderSelection(a);assert len(c.selectedCapsuleIds)==2
    dest=tmp_path/"extracted";dest.mkdir()
    c.extractSelectedToFolder(QUrl.fromLocalFile(str(dest)));_wait(app,lambda:not c.busy)
    assert (dest/"Chapter"/targets[0].name).read_bytes()==targets[0].read_bytes()
    assert (dest/"Chapter"/"Sub"/targets[1].name).read_bytes()==targets[1].read_bytes()
    c.extractIdsToFolder([ids[1]],QUrl.fromLocalFile(str(dest)));_wait(app,lambda:not c.busy)
    assert len(list((dest/"Chapter"/"Sub").iterdir()))==2
    # Cut moves a folder as a unit, changing only its embedded layout.
    c.copyLayoutSelection(True);c.openFolder("");c.pasteLayoutSelection();_assert_only_layout_changed(host,original,tmp_path)
    c.toggleFolderSelection(a);c.copyLayoutSelection(False)
    assert c.pasteLayoutSelection()=="copy"
    c.duplicateInHost("","");_wait(app,lambda:c.capsuleCount==5 and not c.busy)
    copied=next(t for t,n in c._organization.folders.items() if n=="Chapter (2)")
    assert len(c._organization.descendants(copied))==2
    assert set(c._organization.descendants(a))==set(ids[:2])
    assert c._organization.sort_modes[copied]=="name"
    assert c._organization.sort_modes[b]=="type"
    assert not c.canUndoLayout

def test_18_extraction_refuses_symlink_folder(tmp_path, monkeypatch):
    import os
    import subprocess

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    app = QCoreApplication.instance() or QCoreApplication([])
    c = AppController()
    c.saveSettings({"auto_reveal_unencrypted": False, "layout_save_mode": "manual"})
    _, targets, _ = _make_17_host(tmp_path, c, app, [None, None])
    c.showTargetGrid()
    c.createFolder("Unsafe")
    token = next(iter(c._organization.folders))
    cid = c._capsules[0].capsule_id
    c._organization.move([cid], token)
    dest = tmp_path.resolve() / "extracted"
    dest.mkdir()
    outside = tmp_path.resolve() / "outside"
    outside.mkdir()
    link = dest / "Unsafe"
    sentinel = outside / targets[0].name
    sentinel_bytes = b"existing file outside extraction root"
    sentinel.write_bytes(sentinel_bytes)
    errors = []
    completed = []
    decode_calls = []
    c.messageRequested.connect(lambda *args: errors.append(args))
    c.operationCompleted.connect(lambda *args: completed.append(args))

    def unexpected_decode(*args, **kwargs):
        decode_calls.append(args)
        raise AssertionError("Extraction must validate all destinations before decoding.")

    monkeypatch.setattr(c, "_decode_to_cache", unexpected_decode)
    assert cid not in c._revealed

    def verify_refusal(expected):
        errors.clear()
        c.extractIdsToFolder([cid], QUrl.fromLocalFile(str(dest)))
        _wait(app, lambda: not c.busy)
        assert errors == [("Twisted Mirror", expected)]
        assert not decode_calls and not completed and cid not in c._revealed
        assert list(dest.iterdir()) == [link]
        assert list(outside.iterdir()) == [sentinel]
        assert sentinel.read_bytes() == sentinel_bytes

    try:
        try:
            link.symlink_to(outside, target_is_directory=True)
        except OSError as symlink_error:
            if os.name != "nt":
                pytest.skip(f"Symlink creation unavailable: {symlink_error}")
            # A real NTFS junction is an alternative directory redirection on
            # Windows when creating a symbolic link needs unavailable privileges.
            # Fixed temp-relative arguments avoid cmd parsing any user paths.
            try:
                junction = subprocess.run(
                    ["cmd.exe", "/d", "/c", "mklink", "/J", "Unsafe", r"..\outside"],
                    cwd=dest,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
            except OSError as junction_error:
                pytest.skip(
                    f"Symlink creation unavailable: {symlink_error}; "
                    f"Windows junction creation unavailable: {junction_error}"
                )
            if junction.returncode != 0:
                output = (junction.stdout + junction.stderr).decode(errors="replace").strip()
                pytest.skip(
                    f"Symlink creation unavailable: {symlink_error}; "
                    f"Windows junction creation unavailable ({junction.returncode}): {output}"
                )

        # A successful command is not sufficient: the directory must really
        # redirect outside the chosen root before we test extraction.
        assert link.resolve(strict=True) == outside.resolve(strict=True)
        assert not link.resolve(strict=True).is_relative_to(dest)
        native_symlink = link.is_symlink()
        if native_symlink:
            verify_refusal("Extraction refuses symbolic-link directories.")
        else:
            assert os.name == "nt"
            if hasattr(link, "is_junction"):
                assert link.is_junction()
            verify_refusal("Extraction folder escapes the chosen destination.")

        if native_symlink:
            # Also exercise the independent resolved-path guard (used by
            # junctions) on POSIX and on symlink-enabled Windows. The link and
            # its target remain real; only the early symlink check is bypassed.
            original_is_symlink = Path.is_symlink
            with monkeypatch.context() as patch:
                patch.setattr(
                    Path,
                    "is_symlink",
                    lambda path: False if path == link else original_is_symlink(path),
                )
                assert link.resolve(strict=True) == outside.resolve(strict=True)
                verify_refusal("Extraction folder escapes the chosen destination.")
    finally:
        # Never recursively remove a redirected directory; remove only the link.
        if link.is_symlink():
            link.unlink()
        elif os.name == "nt" and os.path.lexists(link):
            link.rmdir()
    assert not os.path.lexists(link)
    assert list(outside.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == sentinel_bytes


def _assert_only_layout_changed(host, original, tmp_path):
    from twisted_mirror.operations import _strip_host
    from twisted_mirror.constants import LAYOUT_OWNER
    from twisted_mirror.organization import sidecar_path
    clean=tmp_path/"layout-removed.png"
    _strip_host(host,clean,capsule_ids={LAYOUT_OWNER})
    assert clean.read_bytes()==original
    assert not sidecar_path(host).exists()


@pytest.mark.parametrize("follow", [False, True])
def test_follow_folders_in_gradual_grid_reveal(tmp_path, monkeypatch, follow):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    app = QCoreApplication.instance() or QCoreApplication([])
    c = AppController()
    c.saveSettings({
        "gradual_reveal": True,
        "grid_reveal_interval_ms": 30,
        "follow_reveal_folders": follow,
        "auto_reveal_unencrypted": False,
    })
    _, _, host = _make_17_host(tmp_path, c, app, [None, None, None, None, "pw"])
    c.showTargetGrid()
    ids = [capsule.capsule_id for capsule in c._capsules]
    org = c._organization
    outer = org.create("Outer")
    org.current = outer
    inner = org.create("Inner")
    org.current = ""
    sibling = org.create("Sibling")
    org.move([ids[1]], inner)
    org.move([ids[2]], sibling)
    org.move([ids[4]], outer)
    c._emit_target_state()
    c.selectAllCapsules()
    selected = set(c.selectedCapsuleIds)
    selected_folders = set(c._selected_folder_ids)
    original = host.read_bytes()
    presented = []

    def observed(index, effect, volume, in_grid):
        presented.append((index, c.currentFolderId, c.rowForCapsule(index), in_grid))
        assert set(c.selectedCapsuleIds) == selected

    c.revealItemPresented.connect(observed)
    c.revealAllUnlocked()
    _wait(app, lambda: not c.operationActive)
    assert c.revealedCapsuleCount == 4  # locked target was skipped
    assert [row[0] for row in presented] == [0, 1, 2, 3]
    assert [row[1] for row in presented] == (["", inner, sibling, ""] if follow else [""] * 4)
    assert all(row[3] for row in presented)
    assert [row[2] >= 0 for row in presented] == ([True] * 4 if follow else [True, False, False, True])
    assert c.targetGridVisible and c.currentFolderId == ""
    assert set(c.selectedCapsuleIds) == selected
    assert set(c._selected_folder_ids) == selected_folders
    assert host.read_bytes() == original  # following is navigation, never a layout edit


def test_follow_folders_interrupt_stays_at_last_reveal(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    app = QCoreApplication.instance() or QCoreApplication([])
    c = AppController()
    c.saveSettings({
        "gradual_reveal": True,
        "grid_reveal_interval_ms": 5000,
        "follow_reveal_folders": True,
        "auto_reveal_unencrypted": False,
    })
    _make_17_host(tmp_path, c, app, [None, None])
    c.showTargetGrid()
    ids = [capsule.capsule_id for capsule in c._capsules]
    org = c._organization
    folder = org.create("First")
    org.move([ids[0]], folder)
    c._emit_target_state()
    c.selectAllCapsules()
    selected = set(c.selectedCapsuleIds)
    c.revealAllUnlocked()
    _wait(app, lambda: c.revealedCapsuleCount == 1 and c.revealProcessActive and not c.busy)
    assert c.currentFolderId == folder
    c.interruptRevealProcess()
    assert not c.revealProcessActive
    assert c.currentFolderId == folder
    assert c.revealedCapsuleCount == 1
    assert set(c.selectedCapsuleIds) == selected


def test_182_large_layout_edits_are_immediate_and_newer_revisions_survive_save(tmp_path,monkeypatch):
    from twisted_mirror.png_chunks import make_chunk
    from twisted_mirror.operations import _write_host
    from twisted_mirror.layout_storage import parse_layout
    from twisted_mirror.organization import sidecar_path
    from twisted_mirror import organization
    import threading
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController()
    base=tmp_path/"base.png";Image.new("RGB",(20,20),"red").save(base)
    large=tmp_path/"large.png"
    _write_host(base,large,[make_chunk(b"ruSt",b"\0"*(33*1024*1024))])
    first=tmp_path/"first.txt";first.write_text("test large carrier")
    second=tmp_path/"second.txt";second.write_text("second")
    host=tmp_path/"embedded-large.png"
    ids=embed_images(large,[first,second],host,BuildOptions("standard_text",65536)).details["capsule_ids"]
    original=host.read_bytes()
    c.loadHost(QUrl.fromLocalFile(str(host)));_wait(app,lambda:c.capsuleCount==2 and not c.busy)
    c.showTargetGrid();c.createFolder("Large")
    assert not c.busy and c.layoutDirty and host.read_bytes()==original
    token=next(iter(c._organization.folders))
    c.clearCapsuleSelection();c.toggleTargetSelection(0)
    c.moveSelectionToFolder(token);assert not c.busy and c._organization.parent(ids[0])==token
    # Hold a real verified save at its entry point while newer drafts change.
    real=organization.replace_layout
    entered=threading.Event();release=threading.Event()
    calls=[]
    def slow(*args,**kwargs):
        # Other controller fixtures may still have queued Qt timers. Gate
        # only this HOST rather than counting their independent autosaves.
        if Path(args[0])!=host:
            return real(*args,**kwargs)
        calls.append(1);entered.set()
        if not release.wait(10):
            raise AssertionError("test timed out waiting for release")
        return real(*args,**kwargs)
    monkeypatch.setattr(organization,"replace_layout",slow)
    c.saveLayout()
    try:
        assert c.layoutSaving and c.operationActive and c.layoutEditable
        _wait(app,entered.is_set)
        c.renameFolder(token,"Newer name")
        c.createFolder("Newer folder")
        c.openFolder(token)
        assert c._organization.folders[token]=="Newer name"
        assert c.layoutSaving and c.currentFolderId==token
        c.selectAllCapsules();selected=c.selectedCapsuleIds[:]
        assert host.read_bytes()==original
    finally:
        release.set()
    _wait(app,lambda:not c.layoutSaving,timeout=20)
    assert c.layoutDirty and c.selectedCapsuleIds==selected and c.currentFolderId==token
    assert parse_layout(host)["folders"][token]=="Large"
    assert c._organization.folders[token]=="Newer name"
    assert len(calls)==1
    c.saveLayout();_wait(app,lambda:not c.layoutSaving,timeout=20)
    assert not c.layoutDirty and parse_layout(host)["folders"][token]=="Newer name"
    assert len(calls)==2 and not sidecar_path(host).exists()
    c.revealCapsuleAt(0)
    _wait(app,lambda:not c.operationActive and c.revealedCapsuleCount==1)
    assert c._revealed[ids[0]].read_bytes()==first.read_bytes()


def test_181_duplicate_layout_failure_does_not_replace_host(tmp_path,monkeypatch):
    from twisted_mirror import operations
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();_,_,host=_make_17_host(tmp_path,c,app,[None,None])
    c.showTargetGrid();c.createFolder("Chapter")
    token=next(iter(c._organization.folders));c.clearCapsuleSelection();c.toggleTargetSelection(0)
    c.moveSelectionToFolder(token);c.openFolder(token);c.selectAllCapsules();c.copyLayoutSelection(False)
    before=host.read_bytes();messages=[];c.messageRequested.connect(lambda *args:messages.append(args))
    def fail(*args,**kwargs):raise TwistedMirrorError("Simulated embedded layout failure.")
    monkeypatch.setattr(operations,"_verify_layout_records",fail)
    c.duplicateInHost("","");_wait(app,lambda:not c.busy)
    assert c.capsuleCount==2 and host.read_bytes()==before
    assert messages and c.layoutDirty and not list(tmp_path.glob("*.tm-write.lock"))


def test_181_controller_legacy_migration_preserves_access(tmp_path,monkeypatch):
    from twisted_mirror.organization import sidecar_path
    from twisted_mirror.layout_storage import parse_layout
    import json
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"reveal_with_unlocks":False});_,targets,host=_make_17_host(tmp_path,c,app,["pw",None])
    ids=[x.capsule_id for x in c._capsules]
    legacy={"version":1,"folders":{"folder:a":"Imported"},"children":{"":["folder:a",ids[1]],"folder:a":[ids[0]]}}
    c.clearHost();sidecar_path(host).write_text(json.dumps(legacy))
    c.loadHost(QUrl.fromLocalFile(str(host)));_wait(app,lambda:c.capsuleCount==2 and not c.busy)
    assert c.legacyLayoutImported and c._organization.parent(ids[0])=="folder:a"
    c.embedLegacyLayout();_wait(app,lambda:not c.layoutSaving)
    assert parse_layout(host)["folders"]==legacy["folders"]
    assert not c.legacyLayoutImported and not sidecar_path(host).exists()
    c.openFolder("folder:a");c.unlockMatching("pw");_wait(app,lambda:c.lockedCapsuleCount==0 and not c.busy)
    c.revealCapsuleAt(0);_wait(app,lambda:c.revealedCapsuleCount==1 and not c.operationActive)
    assert c._revealed[ids[0]].read_bytes()==targets[0].read_bytes()


def test_182_dirty_host_switch_save_cancel_discard(tmp_path,monkeypatch):
    from twisted_mirror.layout_storage import parse_layout
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"layout_save_mode":"manual"})
    _,_,host=_make_17_host(tmp_path,c,app,[None,None])
    second=tmp_path/"second.png";Image.new("RGB",(20,20),"red").save(second)
    c.showTargetGrid();c.createFolder("Keep this")
    token=next(iter(c._organization.folders));prompts=[]
    c.layoutLeaveRequested.connect(lambda *args:prompts.append(args))
    c.loadHost(QUrl.fromLocalFile(str(second)))
    assert prompts and c.layoutDirty and c._host_path==host
    c.resolveLayoutLeave("cancel")
    assert c._host_path==host and c.layoutDirty
    c.loadHost(QUrl.fromLocalFile(str(second)));c.resolveLayoutLeave("save")
    _wait(app,lambda:c._host_path==second and not c.operationActive)
    assert parse_layout(host)["folders"][token]=="Keep this"
    c.loadHost(QUrl.fromLocalFile(str(host)));_wait(app,lambda:not c.operationActive and c.capsuleCount==2)
    c.renameFolder(token,"Discard this")
    assert c.layoutDirty
    c.clearHost();assert c.hasHost and c.layoutDirty
    c.resolveLayoutLeave("discard")
    assert not c.hasHost and parse_layout(host)["folders"][token]=="Keep this"


def test_182_debounced_autosave_coalesces_many_edits(tmp_path,monkeypatch):
    from twisted_mirror import organization
    from twisted_mirror.layout_storage import parse_layout
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"layout_save_mode":"auto","layout_autosave_delay_ms":1000})
    _,_,host=_make_17_host(tmp_path,c,app,[None,None])
    original=host.read_bytes();real=organization.replace_layout;calls=[]
    def count(*args,**kwargs):
        if Path(args[0])==host:
            calls.append(1)
        return real(*args,**kwargs)
    monkeypatch.setattr(organization,"replace_layout",count)
    for n in range(10):
        c.createFolder(f"Folder {n}")
        assert not c.busy
    assert host.read_bytes()==original and c.layoutDirty and calls==[]
    _wait(app,lambda:not c.layoutDirty and not c.operationActive,timeout=10)
    assert len(calls)==1 and len(parse_layout(host)["folders"])==10


def test_182_save_failure_keeps_draft_for_retry(tmp_path,monkeypatch):
    from twisted_mirror import organization
    from twisted_mirror.layout_storage import parse_layout
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"layout_save_mode":"manual"})
    _,_,host=_make_17_host(tmp_path,c,app,[None,None])
    original=host.read_bytes()
    c.createFolder("Draft");real=organization.replace_layout
    def fail(*args,**kwargs):raise TwistedMirrorError("Simulated disk failure")
    monkeypatch.setattr(organization,"replace_layout",fail)
    c.saveLayout();_wait(app,lambda:not c.layoutSaving)
    assert c.layoutDirty and "failed" in c.layoutSaveStatus and host.read_bytes()==original
    assert "Draft" in c._organization.folders.values()
    monkeypatch.setattr(organization,"replace_layout",real)
    c.saveLayout();_wait(app,lambda:not c.layoutSaving and not c.layoutDirty)
    assert "Draft" in parse_layout(host)["folders"].values()


def test_182_unsaved_layout_included_in_protection_and_removal(tmp_path,monkeypatch):
    from twisted_mirror import organization
    from twisted_mirror.layout_storage import parse_layout
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"layout_save_mode":"manual","rewrite_original_on_removal":False})
    _,targets,host=_make_17_host(tmp_path,c,app,[None,None])
    ids=[x.capsule_id for x in c._capsules]
    c.createFolder("Draft");folder=next(iter(c._organization.folders))
    c.clearCapsuleSelection();c.toggleTargetSelection(0);c.moveSelectionToFolder(folder)
    assert c.layoutDirty and parse_layout(host) is None
    # True capsule changes must carry the draft in the same writer. A
    # redundant standalone rewrite would trip this injected failure.
    def fail(*args,**kwargs):raise TwistedMirrorError("Unexpected second layout rewrite")
    monkeypatch.setattr(organization,"replace_layout",fail)
    c.changeSelectedProtection("pw","pw")
    _wait(app,lambda:not c.operationActive and c.protectedUnlockedCount==1,timeout=12)
    assert not c.layoutDirty and parse_layout(host)["children"][folder]==[ids[0]]
    c.renameFolder(folder,"New draft")
    c.clearCapsuleSelection();c.toggleTargetSelection(next(i for i,x in enumerate(c._capsules) if x.capsule_id==ids[1]))
    output=tmp_path/"partial.png"
    c.removeSelectedCapsules(QUrl.fromLocalFile(str(output)))
    _wait(app,lambda:not c.operationActive and c._host_path==output and c.capsuleCount==1,timeout=12)
    assert not c.layoutDirty and parse_layout(output)["folders"][folder]=="New draft"
    assert ids[1] not in str(parse_layout(output)) and c._organization.parent(ids[0])==folder


def test_182_fast_mkv_controller_smart_autosave(tmp_path,monkeypatch):
    from twisted_mirror import operations
    from twisted_mirror.layout_storage import parse_layout
    import shutil,subprocess
    if not shutil.which("ffmpeg"):
        pytest.skip("Optional native-media fixture generation needs ffmpeg.")
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"layout_save_mode":"manual","layout_autosave_delay_ms":1000})
    base=tmp_path/"base.mkv"
    subprocess.run(["ffmpeg","-v","error","-f","lavfi","-i","testsrc2=s=64x48:r=12","-t","1","-c:v","ffv1",str(base)],check=True,timeout=15)
    target=tmp_path/"target.txt";target.write_text("Native layout test")
    out=tmp_path/"bundle.mkv";cid=embed_images(base,[target],out,BuildOptions("standard_text",65536)).details["capsule_ids"][0]
    c.loadHost(QUrl.fromLocalFile(str(out)));_wait(app,lambda:c.capsuleCount==1 and not c.operationActive)
    c.showTargetGrid();c.createFolder("First");token=next(iter(c._organization.folders))
    c.saveLayout();_wait(app,lambda:not c.layoutSaving and not c.layoutDirty)
    assert c.layoutFastSave
    stat=out.stat()
    def fail(*args,**kwargs):raise TwistedMirrorError("Fast path fell back to a full rewrite")
    monkeypatch.setattr(operations,"_write_host",fail)
    c.saveSettings({"layout_save_mode":"smart","layout_autosave_delay_ms":1000})
    c.renameFolder(token,"Second")
    _wait(app,lambda:not c.layoutDirty and not c.operationActive,timeout=12)
    assert out.stat().st_ino==stat.st_ino and out.stat().st_size==stat.st_size
    assert parse_layout(out)["folders"][token]=="Second"
    assert decode_capsule(out,capsule_id=cid,max_target_bytes=32*1024*1024).data==target.read_bytes()


def test_182_rebase_keeps_draft_requires_verified_retry(tmp_path,monkeypatch):
    from twisted_mirror import organization
    from twisted_mirror.layout_storage import parse_layout
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController();c.saveSettings({"layout_save_mode":"manual"})
    _,_,host=_make_17_host(tmp_path,c,app,[None,None])
    live=c._organization
    c.createFolder("Draft");draft=live.snapshot()
    external=organization.Organization(host,live.ids)
    external.create("External")
    assert "External" in parse_layout(host)["folders"].values()
    c.saveLayout();_wait(app,lambda:not c.layoutSaving)
    assert c.layoutRebaseAvailable and c.layoutDirty and live.snapshot()==draft
    c.reloadAndKeepLayout();_wait(app,lambda:not c.operationActive)
    assert live.snapshot()==draft and live.require_full_save and not c.layoutRebaseAvailable
    assert "External" in parse_layout(host)["folders"].values()
    real=organization.replace_layout
    calls=[]
    def record(*args,**kwargs):
        calls.append(kwargs.get("force_full",False))
        return real(*args,**kwargs)
    monkeypatch.setattr(organization,"replace_layout",record)
    c.saveLayout();_wait(app,lambda:not c.layoutSaving and not c.layoutDirty)
    assert calls==[True] and parse_layout(host)==draft


def test_183_folder_categories_all_sort_modes_and_stable_selection(tmp_path,monkeypatch):
    from twisted_mirror.layout_storage import parse_layout
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController()
    c.saveSettings({"layout_save_mode":"manual","auto_reveal_unencrypted":False})
    plain=tmp_path/"plain.png";Image.new("RGB",(24,24),"navy").save(plain)
    zulu=tmp_path/"Zulu.txt";zulu.write_text("z"*1024)
    beta=tmp_path/"Beta.png";Image.new("RGB",(18,18),"gold").save(beta)
    alpha=tmp_path/"Alpha.txt";alpha.write_text("alpha")
    host=tmp_path/"host.png"
    embed_images(plain,[zulu,beta,alpha],host,BuildOptions("standard_text",65536,hide_encrypted_details=False),
                 target_passwords=[None,None,"pw"])
    c.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(app,lambda:c.capsuleCount==3 and not c.busy)
    c.showTargetGrid()
    ids=[cap.capsule_id for cap in c._capsules]
    assert [cap.manifest["target"]["name"] for cap in c._capsules]==[p.name for p in (zulu,beta,alpha)]
    c.createFolder("Zeta");c.createFolder("Alpha")
    org=c._organization
    fz,fa=list(org.folders)
    manual=[fz,fa,*ids]
    rows=lambda: c._target_model._rows
    tokens=lambda:[r["itemId"] for r in rows()]
    assert tokens()==manual and org.children[""]==manual
    c.clearCapsuleSelection();c.toggleFolderSelection(fz);c.toggleTargetSelection(0)
    selected=set(c.selectedCapsuleIds)
    assert selected=={ids[0]} and c._selected_folder_ids=={fz}
    original=host.read_bytes()
    expected={
        "name":[fa,fz,ids[2],ids[1],ids[0]],
        "type":[fa,fz,ids[1],ids[2],ids[0]],
        "size":[fa,fz,ids[2],ids[1],ids[0]],
        "lock":[fa,fz,ids[1],ids[0],ids[2]],
    }
    for mode,order in expected.items():
        c.setGridSort(mode)
        assert tokens()==order and org.children[""]==manual
        assert set(c.selectedCapsuleIds)==selected and c._selected_folder_ids=={fz}
        assert not c.canMoveGridItem(fz,-1) and not c.canMoveGridItem(ids[0],1)
        for index,cid in enumerate(ids):
            row=c.rowForCapsule(index)
            assert row>=2 and rows()[row]["itemId"]==cid and rows()[row]["itemIndex"]==index
    c.setGridSort("manual")
    assert tokens()==manual and host.read_bytes()==original
    # Moving across a category boundary is a genuine no-op, not an
    # invisible change to the dirty draft or undo history.
    revision=org.revision;undo=len(org.undo_stack)
    for token,direction in [(fz,-1),(fa,1),(ids[0],-1),(ids[-1],1)]:
        assert not c.canMoveGridItem(token,direction)
        c.moveGridItem(token,direction)
    assert org.revision==revision and len(org.undo_stack)==undo and tokens()==manual
    assert c.canMoveGridItem(fa,-1) and c.canMoveGridItem(ids[-1],-1)
    c.moveGridItem(fa,-1);c.moveGridItem(ids[-1],-1)
    assert tokens()==[fa,fz,ids[0],ids[2],ids[1]]
    assert set(c.selectedCapsuleIds)==selected and c._selected_folder_ids=={fz}
    c.layoutHistory(False);c.layoutHistory(False)
    assert tokens()==manual
    c.layoutHistory(True);c.layoutHistory(True)
    expected_root=tokens()
    # Folder-specific order/sort still applies one level down.
    c.openFolder(fz);c.createFolder("Inner B");c.createFolder("Inner A")
    innerb,innera=[t for t in org.folders if t not in {fz,fa}]
    org.move([ids[1]],fz);c._emit_target_state()
    assert tokens()==[innerb,innera,ids[1]]
    c.setGridSort("name");assert tokens()==[innera,innerb,ids[1]]
    c.openFolder("")
    expected_root.remove(ids[1])
    assert tokens()==expected_root and c.gridSort=="manual"
    c.saveLayout();_wait(app,lambda:not c.layoutSaving and not c.layoutDirty)
    stored=parse_layout(host)
    assert stored["children"][""]==expected_root
    assert stored["children"][fz]==[innerb,innera,ids[1]]
    assert stored["sort_modes"][fz]=="name"
    c.loadHost(QUrl.fromLocalFile(str(host)))
    _wait(app,lambda:not c.busy)
    assert tokens()==expected_root
    c.openFolder(fz);assert tokens()==[innera,innerb,ids[1]]


def test_183_pending_targets_keep_input_order(tmp_path,monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME",str(tmp_path/"config"))
    app=QCoreApplication.instance() or QCoreApplication([])
    c=AppController()
    paths=[]
    for name in ("Zeta","Alpha"):
        path=tmp_path/(name+".png");Image.new("RGB",(12,12),"blue").save(path);paths.append(path)
    c.loadTargets([QUrl.fromLocalFile(str(path)) for path in paths])
    _wait(app,lambda:c.targetCount==2 and not c.busy)
    assert [r["name"] for r in c._target_model._rows]==[p.name for p in paths]
