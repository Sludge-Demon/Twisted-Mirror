Unicode true
RequestExecutionLevel admin
ManifestSupportedOS all
SetCompressor /SOLID lzma
!include "MUI2.nsh"
!include "LogicLib.nsh"
!include "x64.nsh"
!include "Sections.nsh"
!include "${PAYLOAD_INCLUDE}"
!define PRODUCT "Twisted Mirror"
!define APP_KEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\TwistedMirror"
!define MENU_DIR "$SMPROGRAMS\Twisted Mirror"
!define MENU_LINK "$SMPROGRAMS\Twisted Mirror\Twisted Mirror.lnk"
!define DESKTOP_LINK "$DESKTOP\Twisted Mirror.lnk"
Name "${PRODUCT} ${TM_VERSION}"
OutFile "${SETUP_OUTPUT}"
InstallDir "$PROGRAMFILES64\Twisted Mirror"
Icon "${SETUP_ICON}"
UninstallIcon "${SETUP_ICON}"
BrandingText "Twisted Mirror"
VIProductVersion "${TM_VERSION}.0"
VIAddVersionKey "ProductName" "${PRODUCT}"
VIAddVersionKey "FileDescription" "Twisted Mirror offline setup (x64)"
VIAddVersionKey "FileVersion" "${TM_VERSION}"
VIAddVersionKey "ProductVersion" "${TM_VERSION}"
VIAddVersionKey "CompanyName" "SD"
VIAddVersionKey "LegalCopyright" "Twisted Mirror contributors"

!define MUI_ABORTWARNING
!define MUI_FINISHPAGE_TEXT "Setup is complete. Open Twisted Mirror from the Start menu.$\r$\n$\r$\nSetup does not launch the application as Administrator."
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_DIRECTORY
!insertmacro MUI_PAGE_INSTFILES
!insertmacro MUI_PAGE_FINISH
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "English"

Var Managed
Var OldDesktop
Var WantDesktop
Var RegisteredPath
Var RegisteredVersion
Var RegisteredOwner

!macro StopSetup REASON
    SetErrorLevel 1
    MessageBox MB_OK|MB_ICONSTOP "${REASON}" /SD IDOK
    Abort
!macroend

!macro CheckWrite
    ${If} ${Errors}
        !insertmacro StopSetup "Setup could not write an owned file. Check permissions or close Twisted Mirror, then repair this version or uninstall it."
    ${EndIf}
!macroend

!macro SafetyFunctions PREFIX
Function ${PREFIX}CheckDirectory
    Exch $0
    Push $1
    Push $2
    System::Call 'kernel32::GetFileAttributesW(w r0) i .r1 ?e'
    Pop $2
    ${If} $1 == -1
        ${If} $2 != 2
        ${AndIf} $2 != 3
            !insertmacro StopSetup "Cannot safely inspect directory:$\r$\n$0"
        ${EndIf}
    ${Else}
        IntOp $2 $1 & 0x410
        ${If} $2 != 16
            !insertmacro StopSetup "Setup refuses a non-directory, symbolic link, junction, or reparse point:$\r$\n$0"
        ${EndIf}
    ${EndIf}
    Pop $2
    Pop $1
    Pop $0
FunctionEnd

 ; Lexical parent for already absolute DOS paths. Unlike the NSIS
; GetFullPathName instruction, this never needs any directory to exist.
Function ${PREFIX}ParentPath
    Exch $0
    Push $1
    Push $2
    StrLen $1 $0
    ${If} $1 > 3
        ${Do}
            IntOp $1 $1 - 1
            StrCpy $2 $0 1 $1
            ${If} $2 == "\"
                ${ExitDo}
            ${EndIf}
            ${If} $1 <= 2
                ${ExitDo}
            ${EndIf}
        ${Loop}
        ${If} $1 == 2
            StrCpy $0 $0 3
        ${Else}
            StrCpy $0 $0 $1
        ${EndIf}
    ${EndIf}
    Pop $2
    Pop $1
    Exch $0
FunctionEnd

Function ${PREFIX}CheckDirectoryTree
    Exch $0
    Push $1
    Push $0
    Call ${PREFIX}ParentPath
    Pop $1
    ; Check ancestors first, so attributes of a child are never inspected
    ; through an unchecked junction or symlink.
    ${If} $1 != $0
        Push $1
        Call ${PREFIX}CheckDirectoryTree
    ${EndIf}
    Push $0
    Call ${PREFIX}CheckDirectory
    Pop $1
    Pop $0
FunctionEnd

Function ${PREFIX}CheckOwnedFile
    Exch $0
    Push $1
    Push $2
    Push $3
    System::Call 'kernel32::GetFileAttributesW(w r0) i .r1 ?e'
    Pop $2
    ${If} $1 == -1
        ${If} $2 != 2
        ${AndIf} $2 != 3
            !insertmacro StopSetup "Cannot safely inspect file:$\r$\n$0"
        ${EndIf}
    ${Else}
        IntOp $2 $1 & 0x410
        ${If} $2 != 0
            !insertmacro StopSetup "Setup refuses a directory or linked file in an owned file location:$\r$\n$0"
        ${EndIf}
        ${If} $Managed != 1
            !insertmacro StopSetup "A file already occupies an installation path. Choose a different folder or remove the existing portable copy yourself:$\r$\n$0"
        ${EndIf}
        ; Exclusive write-access open without writing. Running/mapped
        ; executables and busy files block repair/removal.
        System::Call 'kernel32::CreateFileW(w r0, i 0x40000000, i 0, p 0, i 3, i 0x80, p 0) p .r3'
        ${If} $3 == -1
            !insertmacro StopSetup "An installation file is busy or cannot be safely changed. Close Twisted Mirror and retry:$\r$\n$0"
        ${EndIf}
        ; A hard link can redirect writes into an unrelated file without being
        ; a reparse point. Require an ordinary single-link owned file.
        System::Alloc 52
        Pop $2
        System::Call 'kernel32::GetFileInformationByHandle(p r3, p r2) i .r1'
        ${If} $1 == 0
            System::Free $2
            System::Call 'kernel32::CloseHandle(p r3)'
            !insertmacro StopSetup "Cannot verify file ownership safely:$\r$\n$0"
        ${EndIf}
        System::Call '*$2(i,i,i,i,i,i,i,i,i,i,i.r1)'
        System::Free $2
        System::Call 'kernel32::CloseHandle(p r3)'
        ${If} $1 != 1
            !insertmacro StopSetup "Setup refuses a multiply-linked file:$\r$\n$0"
        ${EndIf}
    ${EndIf}
    Pop $3
    Pop $2
    Pop $1
    Pop $0
FunctionEnd

 ; Normalize a raw user/registry path only after checking its literal syntax.
; GetFullPathNameW works even for a not-yet-created installation directory,
; whereas the NSIS instruction can return a different string or fail when the
; target directory is absent. Never require spelling equality before normalization.
Function ${PREFIX}CanonicalDirectory
    Exch $0
    Push $1
    Push $2
    Push $3
    Push $4
    Push $5
    Push $6
    Push $7

    StrCpy $1 $0 3
    StrCpy $2 $1 2 1
    ${If} $2 != ":\"
        !insertmacro StopSetup "Choose an absolute local-drive installation folder."
    ${EndIf}
    System::Call 'kernel32::GetDriveTypeW(w r1) i .r2'
    ${If} $2 != 3
        !insertmacro StopSetup "Choose a local fixed drive; network or removable destinations are not supported."
    ${EndIf}

    ; Permit one ordinary trailing separator, not duplicate separators,
    ; parent/dot traversal, trailing-dot/space aliases, device names or ADS.
    StrLen $2 $0
    ${If} $2 > 3
        StrCpy $1 $0 1 -1
        ${If} $1 == "\"
            StrCpy $0 $0 -1
        ${EndIf}
    ${EndIf}
    StrLen $2 $0
    ${If} $2 <= 3
        !insertmacro StopSetup "Setup cannot install directly into a drive root."
    ${EndIf}

    StrCpy $2 3
    StrCpy $4 ""
    ${Do}
        StrCpy $1 $0 1 $2
        ${If} $1 == ""
        ${OrIf} $1 == "\"
            StrCpy $5 $4 1 -1
            ${If} $4 == ""
            ${OrIf} $5 == "."
            ${OrIf} $5 == " "
                !insertmacro StopSetup "Installation paths cannot contain empty, dot, parent, or trailing-dot/space components."
            ${EndIf}
            ; DOS device names are invalid even with an extension.
            StrCpy $5 ""
            StrCpy $6 0
            ${Do}
                StrCpy $7 $4 1 $6
                ${If} $7 == ""
                ${OrIf} $7 == "."
                    ${ExitDo}
                ${EndIf}
                StrCpy $5 "$5$7"
                IntOp $6 $6 + 1
            ${Loop}
            ; Spaces immediately before an extension also form DOS aliases.
            ${Do}
                StrCpy $7 $5 1 -1
                ${If} $7 != " "
                    ${ExitDo}
                ${EndIf}
                StrCpy $5 $5 -1
            ${Loop}
            ${If} $5 == "CON"
            ${OrIf} $5 == "PRN"
            ${OrIf} $5 == "AUX"
            ${OrIf} $5 == "NUL"
            ${OrIf} $5 == "CONIN$$"
            ${OrIf} $5 == "CONOUT$$"
                !insertmacro StopSetup "Installation paths cannot contain DOS device names."
            ${EndIf}
            StrLen $6 $5
            ${If} $6 == 4
                StrCpy $7 $5 3
                ${If} $7 == "COM"
                ${OrIf} $7 == "LPT"
                    StrCpy $7 $5 1 3
                    ${If} $7 == "1"
                    ${OrIf} $7 == "2"
                    ${OrIf} $7 == "3"
                    ${OrIf} $7 == "4"
                    ${OrIf} $7 == "5"
                    ${OrIf} $7 == "6"
                    ${OrIf} $7 == "7"
                    ${OrIf} $7 == "8"
                    ${OrIf} $7 == "9"
                    ${OrIf} $7 == "¹"
                    ${OrIf} $7 == "²"
                    ${OrIf} $7 == "³"
                        !insertmacro StopSetup "Installation paths cannot contain DOS device names."
                    ${EndIf}
                ${EndIf}
            ${EndIf}
            ${If} $1 == ""
                ${ExitDo}
            ${EndIf}
            StrCpy $4 ""
        ${Else}
            ${If} $1 == ":"
            ${OrIf} $1 == "*"
            ${OrIf} $1 == "?"
            ${OrIf} $1 == '"'
            ${OrIf} $1 == "<"
            ${OrIf} $1 == ">"
            ${OrIf} $1 == "|"
            ${OrIf} $1 == "/"
                !insertmacro StopSetup "Installation path contains an unsafe character."
            ${EndIf}
            System::Call 'kernel32::GetStringTypeW(i 1, w r1, i 1, *i .r6) i .r7'
            IntOp $6 $6 & 0x20
            ${If} $7 == 0
            ${OrIf} $6 != 0
                !insertmacro StopSetup "Installation path contains an unsafe control character."
            ${EndIf}
            StrCpy $4 "$4$1"
        ${EndIf}
        IntOp $2 $2 + 1
    ${Loop}

    System::Call 'kernel32::GetFullPathNameW(w r0, i ${NSIS_MAX_STRLEN}, w .r1, p 0) i .r2'
    ${If} $2 <= 0
    ${OrIf} $2 >= ${NSIS_MAX_STRLEN}
        !insertmacro StopSetup "Windows could not normalize the installation path."
    ${EndIf}
    StrCpy $0 $1
    Push $0
    Call ${PREFIX}CheckDirectoryTree

    ; Expand existing 8.3 aliases to their long names before ownership and
    ; system-directory comparisons. Preserve a new path's nonexistent suffix.
    StrCpy $3 $0
    ${Do}
        System::Call 'kernel32::GetFileAttributesW(w r3) i .r1 ?e'
        Pop $2
        ${If} $1 != -1
            System::Call 'kernel32::GetLongPathNameW(w r3, w .r5, i ${NSIS_MAX_STRLEN}) i .r6'
            ${If} $6 <= 0
            ${OrIf} $6 >= ${NSIS_MAX_STRLEN}
                !insertmacro StopSetup "Windows could not verify the installation path's long name."
            ${EndIf}
            StrLen $6 $3
            StrCpy $4 $0 "" $6
            StrLen $6 $4
            StrLen $7 $5
            IntOp $6 $6 + $7
            ${If} $6 >= ${NSIS_MAX_STRLEN}
                !insertmacro StopSetup "The normalized installation path is too long."
            ${EndIf}
            StrCpy $0 "$5$4"
            ${ExitDo}
        ${EndIf}
        ${If} $2 != 2
        ${AndIf} $2 != 3
            !insertmacro StopSetup "Cannot safely inspect the installation path."
        ${EndIf}
        Push $3
        Call ${PREFIX}ParentPath
        Pop $5
        ${If} $5 == $3
            !insertmacro StopSetup "No existing local-drive ancestor could be verified."
        ${EndIf}
        StrCpy $3 $5
    ${Loop}
    Push $0
    Call ${PREFIX}CheckDirectoryTree
    Pop $7
    Pop $6
    Pop $5
    Pop $4
    Pop $3
    Pop $2
    Pop $1
    Exch $0
FunctionEnd

Function ${PREFIX}CheckInstallPath
    Push $0
    Push $1
    Push $2
    Push $INSTDIR
    Call ${PREFIX}CanonicalDirectory
    Pop $INSTDIR
    StrLen $2 $INSTDIR
    ${If} $2 >= 240
        !insertmacro StopSetup "Choose a shorter installation folder for the application files."
    ${EndIf}
    ${If} $INSTDIR == "$PROGRAMFILES64"
    ${OrIf} $INSTDIR == "$PROGRAMFILES32"
    ${OrIf} $INSTDIR == "$COMMONFILES64"
    ${OrIf} $INSTDIR == "$COMMONFILES32"
    ${OrIf} $INSTDIR == "$PROFILE"
    ${OrIf} $INSTDIR == "$APPDATA"
    ${OrIf} $INSTDIR == "$LOCALAPPDATA"
        !insertmacro StopSetup "Choose a dedicated application folder, not a shared system or user root."
    ${EndIf}
    ReadRegStr $1 HKLM "SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList" "ProfilesDirectory"
    ExpandEnvStrings $1 $1
    ${If} $INSTDIR == $1
        !insertmacro StopSetup "Choose a dedicated application folder, not the Users root."
    ${EndIf}
    StrCpy $0 "$WINDIR\"
    StrLen $2 $0
    StrCpy $1 $INSTDIR $2
    ${If} $INSTDIR == $WINDIR
    ${OrIf} $1 == $0
        !insertmacro StopSetup "Setup cannot install into the Windows system directory."
    ${EndIf}
    Pop $2
    Pop $1
    Pop $0
FunctionEnd
!macroend
!insertmacro SafetyFunctions ""
!insertmacro SafetyFunctions "un."

Function un.DeleteOwnedFile
    Exch $0
    Push $1
    Push $0
    Call un.ParentPath
    Pop $1
    Push $1
    Call un.CheckDirectoryTree
    Push $0
    Call un.CheckOwnedFile
    IfFileExists "$0" 0 absent
    ClearErrors
    Delete "$0"
    ${If} ${Errors}
        !insertmacro StopSetup "Unable to remove an owned file. Close Twisted Mirror and run Uninstall again:$\r$\n$0"
    ${EndIf}
absent:
    Pop $1
    Pop $0
FunctionEnd

Function .onInit
    ${IfNot} ${RunningX64}
        !insertmacro StopSetup "This setup requires 64-bit Windows."
    ${EndIf}
    SetRegView 64
    SetShellVarContext all
    StrCpy $Managed 0
    StrCpy $OldDesktop 0
    ReadRegStr $RegisteredPath HKLM "${APP_KEY}" "InstallLocation"
    ReadRegStr $RegisteredVersion HKLM "${APP_KEY}" "DisplayVersion"
    ReadRegStr $RegisteredOwner HKLM "${APP_KEY}" "PayloadOwner"
    ${If} $RegisteredPath != ""
        ${If} $RegisteredVersion != "${TM_VERSION}"
        ${OrIf} $RegisteredOwner != "${TM_OWNER}"
            !insertmacro StopSetup "A different Twisted Mirror setup is installed. Uninstall it using Windows Apps first; your AppData settings are preserved."
        ${EndIf}
        StrCpy $Managed 1
        StrCpy $INSTDIR $RegisteredPath
        ReadRegDWORD $OldDesktop HKLM "${APP_KEY}" "DesktopShortcut"
    ${ElseIf} $RegisteredVersion != ""
    ${OrIf} $RegisteredOwner != ""
        !insertmacro StopSetup "The existing installation registration is incomplete. Repair its original setup before proceeding."
    ${EndIf}
FunctionEnd

Function un.onInit
    SetRegView 64
    SetShellVarContext all
    StrCpy $Managed 1
    StrCpy $OldDesktop 0
    ReadRegStr $RegisteredPath HKLM "${APP_KEY}" "InstallLocation"
    ReadRegStr $RegisteredVersion HKLM "${APP_KEY}" "DisplayVersion"
    ReadRegStr $RegisteredOwner HKLM "${APP_KEY}" "PayloadOwner"
    ${If} $RegisteredPath == ""
    ${OrIf} $RegisteredVersion != "${TM_VERSION}"
    ${OrIf} $RegisteredOwner != "${TM_OWNER}"
        !insertmacro StopSetup "This uninstaller does not match the registered installation. No files have been removed."
    ${EndIf}
    Call un.CheckInstallPath
    Push $RegisteredPath
    Call un.CanonicalDirectory
    Pop $RegisteredPath
    ${If} $RegisteredPath != $INSTDIR
        !insertmacro StopSetup "This uninstaller does not match the registered installation. No files have been removed."
    ${EndIf}
    ReadRegDWORD $OldDesktop HKLM "${APP_KEY}" "DesktopShortcut"
FunctionEnd

Section "Twisted Mirror (required)" MainSection
    SectionIn RO
    ; The generated File commands run inside InstallApplication, not this
    ; section, so NSIS otherwise reports 0 KB on the directory page.
    AddSize ${TM_REQUIRED_KIB}
    ; A preflight function executes after section declarations, so the optional
    ; shortcut section's compile-time ID is known.
    Call InstallApplication
SectionEnd

Section /o "Desktop shortcut (all users)" DesktopSection
    Push "$DESKTOP"
    Call CheckDirectoryTree
    Push $Managed
    StrCpy $Managed $OldDesktop
    Push "${DESKTOP_LINK}"
    Call CheckOwnedFile
    Pop $Managed
    ClearErrors
    WriteRegDWORD HKLM "${APP_KEY}" "DesktopShortcut" 1
    !insertmacro CheckWrite
    CreateShortcut "${DESKTOP_LINK}" "$INSTDIR\TwistedMirror.exe" "" "$INSTDIR\TwistedMirror.exe" 0
    !insertmacro CheckWrite
SectionEnd

Function InstallApplication
    SetRegView 64
    SetShellVarContext all
    Call CheckInstallPath
    ${If} $Managed == 1
        Push $RegisteredPath
        Call CanonicalDirectory
        Pop $RegisteredPath
        ${If} $RegisteredPath != $INSTDIR
            !insertmacro StopSetup "Repair must use the registered installation folder. Uninstall first to relocate it."
        ${EndIf}
    ${EndIf}
    !insertmacro PreflightInstall
    Push "${MENU_DIR}"
    Call CheckDirectoryTree
    Push "${MENU_LINK}"
    Call CheckOwnedFile
    SectionGetFlags ${DesktopSection} $0
    IntOp $WantDesktop $0 & ${SF_SELECTED}
    ${If} $WantDesktop != 0
    ${OrIf} $OldDesktop == 1
        Push "$DESKTOP"
        Call CheckDirectoryTree
        Push $Managed
        StrCpy $Managed $OldDesktop
        Push "${DESKTOP_LINK}"
        Call CheckOwnedFile
        Pop $Managed
    ${EndIf}

    ; Register exact ownership and write the generated uninstaller before
    ; payload files so a partial write can be repaired using this setup.
    ClearErrors
    CreateDirectory "$INSTDIR"
    !insertmacro CheckWrite
    Push $INSTDIR
    Call CheckDirectoryTree
    SetOutPath "$INSTDIR"
    ClearErrors
    WriteUninstaller "$INSTDIR\Uninstall.exe"
    !insertmacro CheckWrite
    ClearErrors
    WriteRegStr HKLM "${APP_KEY}" "DisplayName" "${PRODUCT}"
    WriteRegStr HKLM "${APP_KEY}" "DisplayVersion" "${TM_VERSION}"
    WriteRegStr HKLM "${APP_KEY}" "Publisher" "Sludge Demon"
    WriteRegStr HKLM "${APP_KEY}" "InstallLocation" "$INSTDIR"
    WriteRegStr HKLM "${APP_KEY}" "PayloadOwner" "${TM_OWNER}"
    WriteRegStr HKLM "${APP_KEY}" "DisplayIcon" "$INSTDIR\TwistedMirror.exe"
    WriteRegStr HKLM "${APP_KEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
    WriteRegStr HKLM "${APP_KEY}" "QuietUninstallString" '"$INSTDIR\Uninstall.exe" /S'
    WriteRegDWORD HKLM "${APP_KEY}" "NoModify" 1
    WriteRegDWORD HKLM "${APP_KEY}" "NoRepair" 1
    WriteRegDWORD HKLM "${APP_KEY}" "EstimatedSize" ${TM_REQUIRED_KIB}
    WriteRegDWORD HKLM "${APP_KEY}" "DesktopShortcut" $OldDesktop
    !insertmacro CheckWrite

    SetOverwrite on
    !insertmacro InstallPayload
    ClearErrors
    CreateDirectory "${MENU_DIR}"
    !insertmacro CheckWrite
    Push "${MENU_DIR}"
    Call CheckDirectoryTree
    Push "${MENU_LINK}"
    Call CheckOwnedFile
    ClearErrors
    SetOutPath "$INSTDIR"
    CreateShortcut "${MENU_LINK}" "$INSTDIR\TwistedMirror.exe" "" "$INSTDIR\TwistedMirror.exe" 0
    !insertmacro CheckWrite
    ${If} $WantDesktop == 0
    ${AndIf} $OldDesktop == 1
        Push "${DESKTOP_LINK}"
        Call CheckOwnedFile
        ClearErrors
        Delete "${DESKTOP_LINK}"
        !insertmacro CheckWrite
        WriteRegDWORD HKLM "${APP_KEY}" "DesktopShortcut" 0
    ${EndIf}
FunctionEnd

Section "Uninstall"
    SetShellVarContext all
    SetRegView 64
    SetOutPath "$TEMP"
    Call un.CheckInstallPath
    !insertmacro PreflightUninstall
    Push "${MENU_DIR}"
    Call un.CheckDirectoryTree
    Push "${MENU_LINK}"
    Call un.CheckOwnedFile
    ${If} $OldDesktop == 1
        Push "$DESKTOP"
        Call un.CheckDirectoryTree
        Push "${DESKTOP_LINK}"
        Call un.CheckOwnedFile
    ${EndIf}
    !insertmacro UninstallPayload
    Push "${MENU_LINK}"
    Call un.DeleteOwnedFile
    RMDir "${MENU_DIR}"
    ${If} $OldDesktop == 1
        Push "${DESKTOP_LINK}"
        Call un.DeleteOwnedFile
    ${EndIf}
    !insertmacro RemoveOwnedDirs
    Push "$INSTDIR\Uninstall.exe"
    Call un.DeleteOwnedFile
    RMDir "$INSTDIR"
    ClearErrors
    DeleteRegKey HKLM "${APP_KEY}"
SectionEnd
