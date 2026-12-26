"""Per-user preferences, safe portable migration and packaging isolation."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from twisted_mirror.settings import AppSettings, SettingsStore


@pytest.mark.parametrize("platform,root", [("win32","appdata"),("linux","config")])
def test_per_user_migration_once_and_portable_override(tmp_path,monkeypatch,platform,root):
    monkeypatch.setattr(sys,"platform",platform)
    exe1=tmp_path/"old-executable";exe2=tmp_path/"moved-executable"
    exe1.mkdir();exe2.mkdir()
    original={"default_output_folder":str(tmp_path),"profile":"private_text","audio_volume":13,
              "right_click_cooldown_ms":700,"appearance_colors":{"selection":"#123456"}}
    portable=exe1/"settings.json"
    payload=json.dumps(original,indent=2).encode()
    portable.write_bytes(payload)
    store=SettingsStore(import_portable=True,executable_dir=exe1)
    actual=tmp_path/root/"TwistedMirror"/"settings.json"
    assert store.path==actual and not actual.exists()
    settings=store.load()
    assert settings.audio_volume==13 and settings.right_click_cooldown_ms==700
    assert settings.appearance_colors["selection"]=="#123456"
    assert settings.embedded_output_folder==settings.extracted_output_folder==str(tmp_path)
    assert "Imported" in store.import_status and "retained" in store.import_status
    assert actual.read_bytes()==payload and portable.read_bytes()==payload
    # Moving/copying the executable within this account does not reset or
    # overwrite preferences, even when another adjacent file exists.
    (exe2/"settings.json").write_text(json.dumps({"audio_volume":99}))
    other=SettingsStore(import_portable=True,executable_dir=exe2)
    assert other.path==actual and other.load().audio_volume==13
    assert not other.import_status
    settings.audio_volume=47;other.save(settings)
    assert store.load().audio_volume==47 and portable.read_bytes()==payload
    explicit=SettingsStore(portable=True,import_portable=True,executable_dir=exe2)
    assert explicit.path==exe2/"settings.json" and explicit.load().audio_volume==99
    explicit.save(AppSettings(audio_volume=88))
    assert other.load().audio_volume==47 and explicit.load().audio_volume==88


def test_invalid_existing_user_file_is_never_imported_or_automatically_replaced(tmp_path):
    exe=tmp_path/"exe";exe.mkdir()
    old=exe/"settings.json";old.write_text('{"audio_volume": 9}')
    store=SettingsStore(import_portable=True,executable_dir=exe)
    store.path.parent.mkdir(parents=True)
    broken=b"{really invalid JSON"
    store.path.write_bytes(broken)
    defaults=store.load()
    assert defaults.audio_volume==AppSettings().audio_volume
    assert "no portable import" in store.import_status
    with pytest.raises(OSError,match="explicitly"):
        store.save(AppSettings(audio_volume=12),automatic=True)
    assert store.path.read_bytes()==broken and old.read_text()=='{"audio_volume": 9}'
    store.save(AppSettings(audio_volume=23))
    assert "explicit" in store.import_status and store.load().audio_volume==23
    assert old.read_text()=='{"audio_volume": 9}'


def test_invalid_portable_sidecar_stays_untouched(tmp_path):
    exe=tmp_path/"exe";exe.mkdir()
    old=exe/"settings.json";old.write_bytes(b"not-json")
    store=SettingsStore(import_portable=True,executable_dir=exe)
    assert store.load().audio_volume==AppSettings().audio_volume
    assert "could not be imported" in store.import_status
    assert not store.path.exists() and old.read_bytes()==b"not-json"


def test_import_destination_race_never_overwrites_existing(tmp_path,monkeypatch):
    exe=tmp_path/"exe";exe.mkdir()
    old=exe/"settings.json";old.write_text('{"audio_volume": 9}')
    store=SettingsStore(import_portable=True,executable_dir=exe)
    stage=store._stage
    concurrently_created=b'{"audio_volume": 77}'
    def race(raw):
        temp=stage(raw)
        store.path.write_bytes(concurrently_created)
        return temp
    monkeypatch.setattr(store,"_stage",race)
    assert store.load().audio_volume==77
    assert store.path.read_bytes()==concurrently_created and old.read_text()=='{"audio_volume": 9}'
    assert not list(store.path.parent.glob(".settings-*.tmp"))


def test_unwritable_user_location_preserves_valid_portable_source(tmp_path,monkeypatch):
    exe=tmp_path/"exe";exe.mkdir()
    old=exe/"settings.json";payload=b'{"audio_volume": 26}'
    old.write_bytes(payload)
    store=SettingsStore(import_portable=True,executable_dir=exe)
    def denied(raw):
        raise PermissionError("read-only destination")
    monkeypatch.setattr(store,"_stage",denied)
    assert store.load().audio_volume==26
    assert "this session" in store.import_status and not store.path.exists()
    assert old.read_bytes()==payload
    with pytest.raises(PermissionError):
        store.save(AppSettings(audio_volume=50))
    assert old.read_bytes()==payload and not store.path.exists()


def test_atomic_save_failure_and_unique_staging(tmp_path,monkeypatch):
    store=SettingsStore(base_dir=tmp_path)
    store.save(AppSettings(audio_volume=21))
    original=store.path.read_bytes()
    with monkeypatch.context() as m:
        def fail(*args,**kwargs):
            raise OSError("injected replacement failure")
        m.setattr(os,"replace",fail)
        with pytest.raises(OSError,match="injected"):
            store.save(AppSettings(audio_volume=99))
    assert store.path.read_bytes()==original
    assert not list(tmp_path.glob(".settings-*.tmp"))
    with monkeypatch.context() as m:
        def fail_sync(*args,**kwargs):
            raise OSError("injected flush failure")
        m.setattr(os,"fsync",fail_sync)
        with pytest.raises(OSError,match="flush"):
            store.save(AppSettings(audio_volume=99))
    assert store.path.read_bytes()==original and not list(tmp_path.glob(".settings-*.tmp"))
    # Multiple instances share no staging filename. Last writer wins, but
    # every observed published value must be a complete valid settings object.
    def write(n):
        SettingsStore(base_dir=tmp_path).save(AppSettings(audio_volume=n))
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(write,range(10,26)))
    assert store.load().audio_volume in range(10,26)
    assert not list(tmp_path.glob(".settings-*.tmp"))


def test_controller_automatic_state_does_not_destroy_invalid_settings(tmp_path):
    from PySide6.QtCore import QCoreApplication
    from twisted_mirror.qt_controller import AppController
    app=QCoreApplication.instance() or QCoreApplication([])
    store=SettingsStore(base_dir=tmp_path)
    original=b"{unreadable"
    store.path.write_bytes(original)
    c=AppController(settings_base_dir=tmp_path)
    assert c.settingsPath==str(store.path) and "Automatic saves" in c.settingsImportStatus
    c.saveUiState(1300,800,1,1,.5);c.saveAudioState(44,True);c.saveMetadataWindowState(900,700)
    assert store.path.read_bytes()==original
    c.saveSettings({"audio_volume":55})
    assert store.load().audio_volume==55 and "explicit" in c.settingsImportStatus


def _gui_probe(tmp_path,monkeypatch,*,portable=False,smoke=False):
    """Run actual GUI entry with a simulated packaged executable path."""
    root=Path(__file__).resolve().parents[1]
    exe=tmp_path/"launcher";exe.mkdir()
    old=exe/"settings.json";old.write_text('{"audio_volume": 31}')
    actual=SettingsStore().path
    actual.parent.mkdir(parents=True)
    # No actual config during nonportable migration; test sentinel in smoke.
    if smoke:
        actual.write_text('{"audio_volume": 82}')
    env=dict(os.environ)
    env.update(PYTHONPATH=str(root/"src"), QT_QPA_PLATFORM="offscreen",
               QT_QUICK_BACKEND="software", QT_MEDIA_BACKEND="ffmpeg")
    code="""
import sys
from pathlib import Path
from PySide6.QtGui import QGuiApplication
from twisted_mirror import gui
gui.__compiled__=object()
exe=sys.argv[1]
sys.argv[0]=exe
real=gui.AppController
def capture(**kwargs):
    c=real(**kwargs)
    print("PROBE",c.settingsPath,c.settings["audio_volume"],flush=True)
    return c
gui.AppController=capture
# Exercise real engine/controller construction without waiting indefinitely.
if "--smoke-test" not in sys.argv:
    QGuiApplication.exec=lambda self: 0
raise SystemExit(gui.main(sys.argv[2:]))
"""
    args=[sys.executable,"-c",code,str(exe/"TwistedMirror.exe")]
    if portable: args.append("--portable")
    if smoke: args.append("--smoke-test")
    result=subprocess.run(args,cwd=root,env=env,text=True,capture_output=True,timeout=25)
    output=result.stdout+result.stderr
    if "libEGL.so.1" in output:
        pytest.skip("Qt EGL runtime unavailable")
    assert result.returncode==0,output
    return result.stdout,actual,old


def test_packaged_gui_uses_per_user_settings_and_imports(tmp_path,monkeypatch):
    stdout,actual,old=_gui_probe(tmp_path,monkeypatch)
    assert f"PROBE {actual} 31" in stdout
    assert json.loads(actual.read_text())["audio_volume"]==31
    assert old.read_text()=='{"audio_volume": 31}'


def test_explicit_portable_gui_uses_adjacent_settings(tmp_path,monkeypatch):
    stdout,actual,old=_gui_probe(tmp_path,monkeypatch,portable=True)
    assert f"PROBE {old} 31" in stdout and not actual.exists()


def test_gui_smoke_isolated_even_with_portable_flag(tmp_path,monkeypatch):
    stdout,actual,old=_gui_probe(tmp_path,monkeypatch,portable=True,smoke=True)
    assert f"PROBE {old}" not in stdout and f"PROBE {actual}" not in stdout
    assert "tm-smoke-settings-" in stdout
    assert actual.read_text()=='{"audio_volume": 82}' and old.read_text()=='{"audio_volume": 31}'


def test_builders_isolate_smoke_and_preserve_portable_sidecars():
    root=Path(__file__).resolve().parents[1]
    windows=(root/"scripts/build_windows.ps1").read_text()
    linux=(root/"scripts/build_linux.sh").read_text()
    assert "$env:APPDATA = $SmokeConfig" in windows and "finally {" in windows
    assert 'XDG_CONFIG_HOME="${smoke_config}"' in linux
    assert "$BuildSettings" not in windows and "$ExecutableSettings" not in windows
    assert "settings.json\" \"$(dirname" not in linux
    assert '$_' in windows and 'Name -ne "settings.json"' in windows
    assert "! -name settings.json" in linux
    if shutil.which("bash"):
        subprocess.run(["bash","-n",str(root/"scripts/build_linux.sh")],check=True)


def _win_permission_error(code):
    """Simulate Windows OSError attributes on non-Windows test hosts."""
    exc=PermissionError(13,"injected Windows sharing/access failure")
    exc.winerror=code
    return exc


@pytest.mark.parametrize("winerror",[5,32,33])
def test_atomic_save_retries_transient_windows_sharing_error(tmp_path,monkeypatch,winerror):
    from twisted_mirror import settings as module
    store=SettingsStore(base_dir=tmp_path)
    store.save(AppSettings(audio_volume=21))
    original=store.path.read_bytes()
    replace=os.replace
    calls=[]
    delays=[]
    staged=[]
    def transient(source,destination):
        source=Path(source)
        calls.append((source,Path(destination)))
        assert source.parent==store.path.parent
        assert store.path.read_bytes()==original
        staged.append(source.read_bytes())
        if len(calls)<4:
            raise _win_permission_error(winerror)
        return replace(source,destination)
    monkeypatch.setattr(os,"replace",transient)
    monkeypatch.setattr(module.time,"sleep",delays.append)
    store.save(AppSettings(audio_volume=92))
    assert len(calls)==4 and delays==list(module._SETTINGS_RETRY_DELAYS[:3])
    assert len(set(calls))==1 and len(set(staged))==1
    assert store.load().audio_volume==92
    assert not list(tmp_path.glob(".settings-*.tmp"))


@pytest.mark.parametrize("winerror",[5,32,33])
def test_atomic_save_permanent_windows_failure_is_bounded(tmp_path,monkeypatch,winerror):
    from twisted_mirror import settings as module
    store=SettingsStore(base_dir=tmp_path)
    store.save(AppSettings(audio_volume=21))
    original=store.path.read_bytes()
    failure=_win_permission_error(winerror)
    calls=[];delays=[]
    def permanent(source,destination):
        calls.append(Path(source))
        assert store.path.read_bytes()==original and Path(source).is_file()
        raise failure
    monkeypatch.setattr(os,"replace",permanent)
    monkeypatch.setattr(module.time,"sleep",delays.append)
    with pytest.raises(PermissionError) as caught:
        store.save(AppSettings(audio_volume=99))
    assert caught.value is failure
    assert len(calls)==len(module._SETTINGS_RETRY_DELAYS)+1
    assert tuple(delays)==module._SETTINGS_RETRY_DELAYS and sum(delays)<2
    assert len(set(calls))==1
    assert store.path.read_bytes()==original
    assert not list(tmp_path.glob(".settings-*.tmp"))


@pytest.mark.parametrize("winerror",[None,2,112])
def test_atomic_save_does_not_retry_other_errors(tmp_path,monkeypatch,winerror):
    from twisted_mirror import settings as module
    store=SettingsStore(base_dir=tmp_path)
    store.save(AppSettings(audio_volume=21))
    original=store.path.read_bytes()
    failure=PermissionError(13,"injected nonsharing failure")
    if winerror is not None:
        failure.winerror=winerror
    calls=[]
    def fail(source,destination):
        calls.append(Path(source))
        raise failure
    monkeypatch.setattr(os,"replace",fail)
    monkeypatch.setattr(module.time,"sleep",lambda delay:pytest.fail("unrelated error was retried"))
    with pytest.raises(PermissionError) as caught:
        store.save(AppSettings(audio_volume=99))
    assert caught.value is failure and len(calls)==1
    assert store.path.read_bytes()==original and not list(tmp_path.glob(".settings-*.tmp"))
