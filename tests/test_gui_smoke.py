from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest


def test_qml_window_loads_without_binding_errors(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.update(
        {
            "QT_QPA_PLATFORM": "offscreen",
            "QT_QUICK_BACKEND": "software",
            "QT_MEDIA_BACKEND": "ffmpeg",
            "XDG_CONFIG_HOME": str(tmp_path / "config"),
        }
    )
    completed = subprocess.run(
        [sys.executable, str(project_root / "run_twisted_mirror.py"), "--smoke-test"],
        cwd=project_root,
        env=environment,
        text=True,
        capture_output=True,
        timeout=12,
        check=False,
    )
    diagnostic_output = completed.stdout + completed.stderr
    if "libEGL.so.1" in diagnostic_output:
        pytest.skip("The test container does not provide the Qt EGL runtime library.")
    assert completed.returncode == 0, diagnostic_output
    assert "QQmlApplicationEngine failed" not in diagnostic_output
    assert "Main.qml:" not in diagnostic_output
    assert "MetadataWindow.qml:" not in diagnostic_output
    assert "DocumentViewer.qml:" not in diagnostic_output
    assert "AudioViewer.qml:" not in diagnostic_output
    assert "PdfViewer.qml:" not in diagnostic_output
    assert "VideoViewer.qml:" not in diagnostic_output
    assert "CapsulePicker.qml:" not in diagnostic_output
    assert "Unable to assign [undefined]" not in diagnostic_output
    assert "TypeError:" not in diagnostic_output


def test_native_metadata_window_stages_and_saves(tmp_path: Path) -> None:
    project_root = Path(__file__).resolve().parents[1]
    script = """
import sys
from pathlib import Path
from PIL import Image
from PySide6.QtCore import QUrl
from PySide6.QtGui import QGuiApplication
from PySide6.QtQml import QQmlApplicationEngine, QJSValue
from PySide6.QtCore import QMetaObject, Q_ARG
from twisted_mirror.metadata_controller import MetadataController
from twisted_mirror.qt_controller import AppController
root = Path(sys.argv[1])
area = Path(sys.argv[2])
host = area / 'test.jpg'
out = area / 'edited.jpg'
Image.new('RGB', (32,24), 'navy').save(host,comment=b'old')
from twisted_mirror.gui import configure_qt_style
configure_qt_style()
app = QGuiApplication([])
editor = MetadataController()
messages = []
editor.messageRequested.connect(lambda *args: messages.append(args))
controller = AppController()
engine = QQmlApplicationEngine()
engine.setInitialProperties({'editor':editor,'appController':controller})
engine.load(QUrl.fromLocalFile(str(root / 'src/twisted_mirror/qml/MetadataWindow.qml')))
window, = engine.rootObjects()
url=QUrl.fromLocalFile(str(host)).toString()
assert QMetaObject.invokeMethod(window, 'openFor', Q_ARG('QVariant',url), Q_ARG('QVariant',-1))
app.processEvents()
assert editor.loaded and editor.native and editor.fieldRows[0]['value'] == 'old'
editor.setField('Comment','updated')
editor.saveAs(QUrl.fromLocalFile(str(out)))
app.processEvents()
assert not messages, messages
assert Image.open(out).info['comment']==b'updated'
window.close()
"""
    environment = os.environ.copy()
    environment.update({
        "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": "software",
        "QT_MEDIA_BACKEND":"ffmpeg", "XDG_CONFIG_HOME":str(tmp_path/"config"),
        "PYTHONPATH":os.pathsep.join([str(project_root/"src"),environment.get("PYTHONPATH","")]),
    })
    completed = subprocess.run(
        [sys.executable,"-c",script,str(project_root),str(tmp_path)],
        env=environment,capture_output=True,text=True,timeout=12,check=False,
    )
    diagnostic_output=completed.stdout+completed.stderr
    if "libEGL.so.1" in diagnostic_output:
        pytest.skip("The test container does not provide the Qt EGL runtime library.")
    assert completed.returncode==0,diagnostic_output
    assert "MetadataWindow.qml:" not in diagnostic_output


def test_release_ui_and_builders_include_15_features() -> None:
    project_root = Path(__file__).resolve().parents[1]
    main_qml = (project_root / "src/twisted_mirror/qml/Main.qml").read_text(
        encoding="utf-8"
    )
    build_script = (project_root / "scripts/build_windows.ps1").read_text(
        encoding="utf-8"
    )
    linux_build_script = (project_root / "scripts/build_linux.sh").read_text(
        encoding="utf-8"
    )
    icon = project_root / "src/twisted_mirror/assets/twisted-mirror.ico"

    assert 'fullText: imagePane.revealAllRunning ? "Interrupt" : "Reveal All"' in main_qml
    assert main_qml.index('text: "Extract All"') < main_qml.index('text: "Remove All"')
    assert "passwordClusters" in main_qml
    assert "ScrollView" in main_qml
    assert 'iconText: "▦"' in main_qml
    assert 'operationName: "Return to Grid"' in main_qml
    assert "toggleTargetSelection" in main_qml
    assert 'text: selected ? "Deselect" : "Select"' in main_qml
    assert 'text: "Unlock"' in main_qml and 'text: "Lock"' in main_qml
    assert "controller.actionLockedCount" in main_qml and "controller.actionUnlockedCount" in main_qml
    assert 'controller.selectedCapsulesAllRevealed ? "Hide" : "Reveal"' in main_qml
    # The obsolete raw-pixel restore was deliberately replaced in 1.8.6.
    # Require the identity-based restoration and invalidation mechanisms.
    assert "savedGridY" not in main_qml
    assert "captureGridViewport" in main_qml
    assert "gridRowForToken(saved.anchors[i].token)" in main_qml
    assert "gridViewportRequested" in (project_root / "src/twisted_mirror/qt_controller.py").read_text(encoding="utf-8")
    assert "onGridViewportRequested" in main_qml
    assert "viewportRestoreEpoch" in main_qml
    assert "WheelHandler" in main_qml
    assert "targetPreviewSource" in main_qml
    assert "requestVideoThumbnail" in main_qml
    assert 'value: "selection"' in main_qml
    assert "selectedPendingTargetCount" in main_qml
    assert "component HeaderIconButton: HeaderButton" in main_qml
    assert "onSelectionCountChanged" in main_qml
    assert "onPendingEncryptionChanged" in main_qml
    assert "onGridVisibleChanged" in main_qml
    assert "passwordScope.currentIndex = 1" in main_qml
    assert 'imagePane.passwordScopeValue = "selection"' in main_qml
    assert "passwordScopeSync.restart()" in main_qml
    assert "model: passwordScopeModel" in main_qml
    assert "model: [" not in main_qml[main_qml.index("id: passwordScope"):main_qml.index("id: passwordScope") + 500]
    assert "compactHeader" not in main_qml
    assert "compactActionsButton" not in main_qml
    assert 'controller.shortcut("previous_target")' in main_qml
    assert 'controller.shortcut("next_target")' in main_qml
    assert 'sequence: "Return"' in main_qml
    assert 'sequence: "Enter"' in main_qml
    assert "acceptedButtons: Qt.RightButton" in main_qml
    assert "rewrite_original_on_removal" in main_qml
    assert "embedded_output_folder" in main_qml
    assert "extracted_output_folder" in main_qml
    assert "Drawer" not in main_qml
    assert "Collage" not in main_qml
    assert "CapsulePicker" not in main_qml
    assert 'target_button_style !== "text"' in main_qml
    assert "controller.currentTargetKind" in main_qml
    assert (project_root / "src/twisted_mirror/qml/DocumentViewer.qml").is_file()
    assert (project_root / "src/twisted_mirror/qml/AudioViewer.qml").is_file()
    assert (project_root / "src/twisted_mirror/qml/PdfViewer.qml").is_file()
    assert (project_root / "src/twisted_mirror/qml/VideoViewer.qml").is_file()
    assert (project_root / "src/twisted_mirror/video_thumbnail.py").is_file()
    assert "$PSCommandPath" in build_script
    assert "$MyInvocation.MyCommand.Path" in build_script
    assert "[System.IO.Path]::GetDirectoryName($ScriptPath)" in build_script
    assert "Split-Path -LiteralPath $ScriptPath -Parent" not in build_script
    assert "[System.IO.Path]::GetFullPath" in build_script
    assert "Test-Path -LiteralPath $ProjectMarker -PathType Leaf" in build_script
    assert "Get-FileHash -LiteralPath $PublishedExe" in build_script
    assert "Test-Path -LiteralPath $PublishedExe -PathType Leaf" in build_script
    assert "Copy-Item -LiteralPath $BuiltExe -Destination $PublishedExe" in build_script
    assert "Set-Content -LiteralPath $ChecksumPath" in build_script
    assert "(Get-FileHash -Algorithm SHA256 $PublishedExe).Hash" not in build_script
    assert 'Write-Host "Project root: $ProjectRoot"' in build_script
    assert '(Resolve-Path (Join-Path $PSScriptRoot "..")).Path' not in build_script
    pdf_qml = (project_root / "src/twisted_mirror/qml/PdfViewer.qml").read_text(
        encoding="utf-8"
    )
    assert "clip: true" in pdf_qml
    assert "scaleToWidth" in pdf_qml
    assert "scaleToPage" in pdf_qml
    assert "goToPage" in pdf_qml
    assert "*.rtf" in main_qml
    assert "*.fb2" in main_qml
    assert "*.pdf" in main_qml
    assert "*.djvu" in main_qml
    assert "*.mp4" in main_qml
    assert "--windows-icon-from-ico=" in build_script
    assert '"--product-version=1.0.0"' in build_script
    assert '"--file-version=1.0.0"' in build_script
    assert "--include-qt-plugins=platforms,platforminputcontexts,generic,imageformats,iconengines,multimedia,qml" in linux_build_script
    assert "wayland-shell-integration,qml" not in linux_build_script
    assert "--product-version=1.0.0" in linux_build_script
    assert icon.read_bytes()[:4] == b"\x00\x00\x01\x00"


def test_active_grid_drag_checkmark_focus_and_color_scheme(tmp_path):
    project_root=Path(__file__).resolve().parents[1]
    environment=os.environ.copy()
    environment.pop("QT_QUICK_CONTROLS_STYLE",None)
    environment.update({"QT_QPA_PLATFORM":"offscreen","QT_QUICK_BACKEND":"software",
                        "QT_MEDIA_BACKEND":"ffmpeg","XDG_CONFIG_HOME":str(tmp_path/"config"),
                        "PYTHONPATH":os.pathsep.join([str(project_root/"src"),environment.get("PYTHONPATH","")])})
    completed=subprocess.run([sys.executable,str(project_root/"tests/fixtures/gui_17_active.py"),str(tmp_path/"fixtures")],
                             cwd=project_root,env=environment,capture_output=True,text=True,timeout=25)
    diagnostics=completed.stdout+completed.stderr
    if "libEGL.so.1" in diagnostics:pytest.skip("Qt EGL not available")
    assert completed.returncode==0, diagnostics
    assert "GUI active OK" in diagnostics
    assert "TypeError:" not in diagnostics and "ReferenceError:" not in diagnostics, diagnostics


def test_active_unified_lock_folder_selection_and_drop_gap(tmp_path):
    project_root=Path(__file__).resolve().parents[1]
    environment=os.environ.copy()
    environment.pop("QT_QUICK_CONTROLS_STYLE",None)
    environment.update({"QT_QPA_PLATFORM":"offscreen","QT_QUICK_BACKEND":"software",
                        "QT_MEDIA_BACKEND":"ffmpeg","XDG_CONFIG_HOME":str(tmp_path/"config"),
                        "PYTHONPATH":os.pathsep.join([str(project_root/"src"),environment.get("PYTHONPATH","")])})
    completed=subprocess.run([sys.executable,str(project_root/"tests/fixtures/gui_18_active.py"),str(tmp_path/"fixtures")],
                             cwd=project_root,env=environment,capture_output=True,text=True,timeout=35)
    diagnostics=completed.stdout+completed.stderr
    if "libEGL.so.1" in diagnostics:pytest.skip("Qt EGL not available")
    assert completed.returncode==0, diagnostics
    assert "GUI 1.8 active OK" in diagnostics
    assert "TypeError:" not in diagnostics and "ReferenceError:" not in diagnostics and "Binding loop" not in diagnostics, diagnostics


def test_active_reveal_follows_nested_folders(tmp_path):
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.pop("QT_QUICK_CONTROLS_STYLE", None)
    environment.update({
        "QT_QPA_PLATFORM": "offscreen",
        "QT_QUICK_BACKEND": "software",
        "QT_MEDIA_BACKEND": "ffmpeg",
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "PYTHONPATH": os.pathsep.join([str(project_root / "src"), environment.get("PYTHONPATH", "")]),
    })
    completed = subprocess.run(
        [sys.executable, str(project_root / "tests/fixtures/gui_reveal_follow.py"), str(tmp_path / "fixtures")],
        cwd=project_root, env=environment, capture_output=True, text=True, timeout=30,
    )
    diagnostics = completed.stdout + completed.stderr
    if "libEGL.so.1" in diagnostics:
        pytest.skip("Qt EGL not available")
    assert completed.returncode == 0, diagnostics
    assert "GUI reveal-follow OK" in diagnostics
    assert "TypeError:" not in diagnostics and "ReferenceError:" not in diagnostics and "Binding loop" not in diagnostics, diagnostics


def test_active_focus_return_consumes_context_gesture(tmp_path):
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.pop("QT_QUICK_CONTROLS_STYLE", None)
    environment.update({
        "QT_QPA_PLATFORM": "offscreen",
        "QT_QUICK_BACKEND": "software",
        "QT_MEDIA_BACKEND": "ffmpeg",
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "PYTHONPATH": os.pathsep.join([str(project_root / "src"), environment.get("PYTHONPATH", "")]),
    })
    completed = subprocess.run(
        [sys.executable, str(project_root / "tests/fixtures/gui_context_gesture.py"), str(tmp_path / "fixtures")],
        cwd=project_root, env=environment, capture_output=True, text=True, timeout=40,
    )
    diagnostics = completed.stdout + completed.stderr
    if "libEGL.so.1" in diagnostics:
        pytest.skip("Qt EGL not available")
    assert completed.returncode == 0, diagnostics
    assert "GUI context gesture OK" in diagnostics
    assert "TypeError:" not in diagnostics and "ReferenceError:" not in diagnostics and "Binding loop" not in diagnostics, diagnostics


def test_active_long_grid_drag_survives_wheel_virtualization(tmp_path):
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.pop("QT_QUICK_CONTROLS_STYLE", None)
    environment.update({
        "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": "software",
        "QT_MEDIA_BACKEND": "ffmpeg", "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "PYTHONPATH": os.pathsep.join([str(project_root / "src"), environment.get("PYTHONPATH", "")]),
    })
    completed = subprocess.run(
        [sys.executable, str(project_root / "tests/fixtures/gui_183_long_drag.py"), str(tmp_path / "fixtures")],
        cwd=project_root, env=environment, capture_output=True, text=True, timeout=60,
    )
    diagnostics = completed.stdout + completed.stderr
    if "libEGL.so.1" in diagnostics:
        pytest.skip("Qt EGL not available")
    assert completed.returncode == 0, diagnostics
    assert "GUI 1.8.3 long drag OK" in diagnostics
    assert "TypeError:" not in diagnostics and "ReferenceError:" not in diagnostics, diagnostics


@pytest.mark.parametrize("scale", ["1", "1.5", "2"])
def test_global_layout_controls_and_folder_picker(tmp_path, scale):
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.pop("QT_QUICK_CONTROLS_STYLE", None)
    environment.update({
        "QT_QPA_PLATFORM": "offscreen",
        "QT_QUICK_BACKEND": "software",
        "QT_MEDIA_BACKEND": "ffmpeg",
        "QT_SCALE_FACTOR": scale,
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "PYTHONPATH": os.pathsep.join([str(project_root / "src"), environment.get("PYTHONPATH", "")]),
    })
    completed = subprocess.run(
        [sys.executable, str(project_root / "tests/fixtures/gui_layout_controls.py"), str(tmp_path / "fixtures")],
        cwd=project_root, env=environment, capture_output=True, text=True, timeout=60,
    )
    diagnostics = completed.stdout + completed.stderr
    if "libEGL.so.1" in diagnostics:
        pytest.skip("Qt EGL not available")
    assert completed.returncode == 0, diagnostics
    assert "GUI global layout controls OK" in diagnostics
    assert "TypeError:" not in diagnostics and "ReferenceError:" not in diagnostics and "Binding loop" not in diagnostics, diagnostics


def test_appearance_presets_preview_cancel_and_persist(tmp_path):
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.pop("QT_QUICK_CONTROLS_STYLE", None)
    environment.update({
        "QT_QPA_PLATFORM": "offscreen",
        "QT_QUICK_BACKEND": "software",
        "QT_MEDIA_BACKEND": "ffmpeg",
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "PYTHONPATH": os.pathsep.join([str(project_root / "src"), environment.get("PYTHONPATH", "")]),
    })
    completed = subprocess.run(
        [sys.executable, str(project_root / "tests/fixtures/gui_appearance_presets.py")],
        cwd=project_root, env=environment, capture_output=True, text=True, timeout=60,
    )
    diagnostics = completed.stdout + completed.stderr
    if "libEGL.so.1" in diagnostics:
        pytest.skip("Qt EGL not available")
    assert completed.returncode == 0, diagnostics
    assert "GUI appearance presets OK" in diagnostics
    assert "TypeError:" not in diagnostics and "ReferenceError:" not in diagnostics and "Binding loop" not in diagnostics, diagnostics


def test_active_focus_navigation_reveals_accessible_hidden_capsules(tmp_path):
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.pop("QT_QUICK_CONTROLS_STYLE", None)
    environment.update({
        "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": "software",
        "QT_MEDIA_BACKEND": "ffmpeg", "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "PYTHONPATH": os.pathsep.join([str(project_root / "src"), environment.get("PYTHONPATH", "")]),
    })
    completed = subprocess.run(
        [sys.executable, str(project_root / "tests/fixtures/gui_focus_navigation.py"), str(tmp_path / "fixtures")],
        cwd=project_root, env=environment, capture_output=True, text=True, timeout=60,
    )
    diagnostics = completed.stdout + completed.stderr
    if "libEGL.so.1" in diagnostics:
        pytest.skip("Qt EGL not available")
    assert completed.returncode == 0, diagnostics
    assert "GUI focus navigation OK" in diagnostics
    assert "TypeError:" not in diagnostics and "ReferenceError:" not in diagnostics and "Binding loop" not in diagnostics, diagnostics


def test_active_unlock_reveal_privacy_and_extraction(tmp_path):
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment.pop("QT_QUICK_CONTROLS_STYLE", None)
    environment.update({
        "QT_QPA_PLATFORM": "offscreen", "QT_QUICK_BACKEND": "software",
        "QT_MEDIA_BACKEND": "ffmpeg", "XDG_CONFIG_HOME": str(tmp_path / "config"),
        "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "PYTHONPATH": os.pathsep.join([str(project_root / "src"), environment.get("PYTHONPATH", "")]),
    })
    completed = subprocess.run(
        [sys.executable, str(project_root / "tests/fixtures/gui_unlock_reveal.py"), str(tmp_path / "fixtures")],
        cwd=project_root, env=environment, capture_output=True, text=True, timeout=60,
    )
    diagnostics = completed.stdout + completed.stderr
    if "libEGL.so.1" in diagnostics:
        pytest.skip("Qt EGL not available")
    assert completed.returncode == 0, diagnostics
    assert "GUI unlock reveal OK" in diagnostics
    assert "TypeError:" not in diagnostics and "ReferenceError:" not in diagnostics and "Binding loop" not in diagnostics, diagnostics
