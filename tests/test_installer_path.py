"""Path-guard structure regressions; real Windows acceptance remains separate."""
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "installer/TwistedMirror.nsi"


def function(name, body=None):
    text = SCRIPT.read_text(encoding="utf-8")
    return text.split("Function " + name + "\n", 1)[1].split("\nFunctionEnd", 1)[0]


def test_new_destination_does_not_require_existing_path_or_raw_string_equality():
    body = function("${PREFIX}CanonicalDirectory")
    assert "GetFullPathNameW" in body
    assert "GetLongPathNameW" in body
    assert "Call ${PREFIX}ParentPath" in body
    assert 'StrCpy $4 $0 "" $6' in body  # retain non-existing suffix
    assert 'StrCpy $0 "$5$4"' in body
    assert "$2 >= ${NSIS_MAX_STRLEN}" in body
    guard = function("${PREFIX}CheckInstallPath")
    assert "Call ${PREFIX}CanonicalDirectory" in guard
    assert "Pop $INSTDIR" in guard
    assert '$0 != $INSTDIR' not in guard
    assert 'GetFullPathName $' not in SCRIPT.read_text(encoding="utf-8")


def test_safety_checks_precede_native_path_normalization():
    body = function("${PREFIX}CanonicalDirectory")
    normalize = body.index("GetFullPathNameW")
    for marker in ('GetDriveTypeW', 'empty, dot, parent', 'DOS device names',
                   'unsafe character', 'unsafe control character'):
        assert body.index(marker) < normalize
    assert body.index("Call ${PREFIX}CheckDirectoryTree", normalize) < body.index("GetLongPathNameW")
    assert body.rindex("Call ${PREFIX}CheckDirectoryTree") > body.index("GetLongPathNameW")
    guard = function("${PREFIX}CheckInstallPath")
    for marker in ('$PROGRAMFILES64', '$PROGRAMFILES32', '$COMMONFILES64',
                   'ProfilesDirectory', '$WINDIR', 'Windows system directory'):
        assert marker in guard
    tree = function("${PREFIX}CheckDirectoryTree")
    assert tree.index("Call ${PREFIX}ParentPath") < tree.index("Call ${PREFIX}CheckDirectoryTree") < tree.index("Call ${PREFIX}CheckDirectory\n")
    directory = function("${PREFIX}CheckDirectory")
    assert "GetFileAttributesW" in directory and "0x410" in directory


def test_repair_and_uninstall_compare_canonical_registered_installation():
    text = SCRIPT.read_text(encoding="utf-8")
    install_preflight = text.split('Repair must use the registered installation folder', 1)[0]
    assert "Call CheckInstallPath" in install_preflight
    assert "Call CanonicalDirectory\n        Pop $RegisteredPath" in install_preflight
    body = function("un.onInit")
    assert body.index("Call un.CheckInstallPath") < body.index("Call un.CanonicalDirectory") < body.index("$RegisteredPath != $INSTDIR")
    delete = function("un.DeleteOwnedFile")
    assert "Call un.ParentPath" in delete
    assert "Call un.CheckDirectoryTree" in delete
    assert "Call un.CheckOwnedFile" in delete
    assert "RMDir /r" not in text
