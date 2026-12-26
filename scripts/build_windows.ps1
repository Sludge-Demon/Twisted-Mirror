param(
    [switch]$Standalone
)

$ErrorActionPreference = "Stop"

# Resolve from this script rather than the caller's working directory.  Some
# Windows PowerShell 5.1 launch paths can leave $PSScriptRoot unavailable; the
# invocation path is a reliable fallback and remains safe with spaces and
# characters such as (), +, @, and [].
$ScriptPath = $PSCommandPath
if ([string]::IsNullOrWhiteSpace($ScriptPath)) {
    $ScriptPath = $MyInvocation.MyCommand.Path
}
if ([string]::IsNullOrWhiteSpace($ScriptPath)) {
    throw "Unable to determine the Windows build script location. Run scripts\build_windows.bat or invoke this .ps1 with PowerShell -File."
}

$ScriptPath = [System.IO.Path]::GetFullPath($ScriptPath)
$ScriptDirectory = [System.IO.Path]::GetDirectoryName($ScriptPath)
if ([string]::IsNullOrWhiteSpace($ScriptDirectory)) {
    throw "Unable to determine the Windows build script directory from: $ScriptPath"
}

$ProjectRoot = [System.IO.Path]::GetFullPath(
    (Join-Path -Path $ScriptDirectory -ChildPath "..")
)
$ProjectMarker = Join-Path -Path $ProjectRoot -ChildPath "pyproject.toml"
if (-not (Test-Path -LiteralPath $ProjectMarker -PathType Leaf)) {
    throw "Resolved project root is invalid (pyproject.toml was not found): $ProjectRoot"
}

Write-Host "Project root: $ProjectRoot"

$BuildVenv = Join-Path -Path $ProjectRoot -ChildPath ".venv-build"
$BuildPython = Join-Path -Path $BuildVenv -ChildPath "Scripts\python.exe"
$BuildRoot = Join-Path -Path $ProjectRoot -ChildPath "build\nuitka-windows"
$ReleaseRoot = Join-Path -Path $ProjectRoot -ChildPath "release\windows-x64"
$Mode = if ($Standalone) { "standalone" } else { "onefile" }

function Invoke-NativeCommand {
    param(
        [Parameter(Mandatory = $true)]
        [string]$FilePath,

        [string[]]$ArgumentList = @()
    )

    $previousErrorActionPreference = $ErrorActionPreference
    $nativeExitCode = 1
    try {
        # Windows PowerShell 5.1 can promote native stderr to NativeCommandError.
        # Let the process finish, then decide success from its real exit code.
        $ErrorActionPreference = "Continue"
        & $FilePath @ArgumentList
        $nativeExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }

    if ($nativeExitCode -ne 0) {
        throw "Command failed with exit code ${nativeExitCode}: $FilePath $($ArgumentList -join ' ')"
    }
}

function Test-BuildDependencies {
    $previousErrorActionPreference = $ErrorActionPreference
    $nativeExitCode = 1
    try {
        $ErrorActionPreference = "Continue"
        & $BuildPython -c "import nuitka, PySide6, PIL, cryptography, pypdf, pytest, ordered_set, zstandard; from pypdf.xmp import XmpInformation; assert hasattr(XmpInformation, 'create')" 2>$null
        $nativeExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }

    return ($nativeExitCode -eq 0)
}

Write-Host "[1/5] Preparing the isolated build environment"
if (-not (Test-Path -LiteralPath $BuildPython -PathType Leaf)) {
    $PythonLauncher = (Get-Command py -ErrorAction Stop).Source
    Invoke-NativeCommand -FilePath $PythonLauncher -ArgumentList @("-3", "-m", "venv", $BuildVenv)
}
if (-not (Test-BuildDependencies)) {
    Invoke-NativeCommand -FilePath $BuildPython -ArgumentList @("-m", "pip", "install", "--upgrade", "pip")
    Invoke-NativeCommand -FilePath $BuildPython -ArgumentList @(
        "-m", "pip", "install",
        "-r", (Join-Path $ProjectRoot "requirements-build.txt"),
        "-r", (Join-Path $ProjectRoot "requirements-dev.txt")
    )
}
$env:PYTHONPATH = Join-Path $ProjectRoot "src"
New-Item -ItemType Directory -Force -Path $BuildRoot | Out-Null
New-Item -ItemType Directory -Force -Path $ReleaseRoot | Out-Null

Write-Host "[2/5] Running the source test suite"
Invoke-NativeCommand -FilePath $BuildPython -ArgumentList @("-m", "pytest", "-q", (Join-Path $ProjectRoot "tests"))

Write-Host "[3/5] Compiling the $Mode offline executable"
$NuitkaArgs = @(
    "-m", "nuitka",
    "--mode=$Mode",
    "--assume-yes-for-downloads",
    "--enable-plugin=pyside6",
    # platformthemes is not shipped by every Windows PySide6 build. The qml
    # token explicitly deploys the imported Qt Quick, PDF, and media modules.
    "--include-qt-plugins=platforms,platforminputcontexts,generic,imageformats,iconengines,multimedia,qml",
    "--include-package=twisted_mirror",
    "--include-package=pypdf",
    "--include-package-data=twisted_mirror",
    "--windows-icon-from-ico=$(Join-Path $ProjectRoot 'src\twisted_mirror\assets\twisted-mirror.ico')",
    "--nofollow-import-to=PySide6.Qt3D*,PySide6.QtCharts,PySide6.QtDataVisualization,PySide6.QtGraphs,PySide6.QtQuick3D*,PySide6.QtWebEngine*,PySide6.QtWebView",
    "--noinclude-data-files=PySide6/Qt/qml/Qt3D/**",
    "--noinclude-data-files=PySide6/Qt/qml/QtCharts/**",
    "--noinclude-data-files=PySide6/Qt/qml/QtDataVisualization/**",
    "--noinclude-data-files=PySide6/Qt/qml/QtGraphs/**",
    "--noinclude-data-files=PySide6/Qt/qml/QtQuick3D/**",
    "--noinclude-data-files=PySide6/Qt/qml/QtWebEngine/**",
    "--noinclude-data-files=PySide6/Qt/qml/QtWebView/**",
    "--output-dir=$BuildRoot",
    "--output-filename=TwistedMirror.exe",
    "--windows-console-mode=attach",
    "--company-name=Twisted Mirror",
    "--product-name=Twisted Mirror",
    "--file-description=Twisted Mirror mixed-media capsule utility",
    "--product-version=1.0.0",
    "--file-version=1.0.0",
    (Join-Path $ProjectRoot "run_twisted_mirror.py")
)
Invoke-NativeCommand -FilePath $BuildPython -ArgumentList $NuitkaArgs

Write-Host "[4/5] Smoke-testing the compiled application"
if ($Standalone) {
    $BuiltExe = Join-Path $BuildRoot "run_twisted_mirror.dist\TwistedMirror.exe"
} else {
    $BuiltExe = Join-Path $BuildRoot "TwistedMirror.exe"
}
Invoke-NativeCommand -FilePath $BuiltExe -ArgumentList @("--cli", "--version")
# The GUI also isolates --smoke-test internally. Set an isolated APPDATA
# here as a second safeguard so a packaging test can never use real preferences.
$SmokeConfig = Join-Path ([System.IO.Path]::GetTempPath()) ("TwistedMirror-smoke-" + [Guid]::NewGuid().ToString("N"))
$PreviousAppData = $env:APPDATA
New-Item -ItemType Directory -Force -Path $SmokeConfig | Out-Null
try {
    $env:APPDATA = $SmokeConfig
    Invoke-NativeCommand -FilePath $BuiltExe -ArgumentList @("--smoke-test")
}
finally {
    if ($null -eq $PreviousAppData) {
        Remove-Item Env:APPDATA -ErrorAction SilentlyContinue
    } else {
        $env:APPDATA = $PreviousAppData
    }
    Remove-Item -LiteralPath $SmokeConfig -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Host "[5/5] Publishing the portable build"
if ($Standalone) {
    $Destination = Join-Path $ReleaseRoot "TwistedMirror.dist"
    if (Test-Path -LiteralPath $Destination) {
        # Keep a prior portable settings file intact for optional migration.
        Get-ChildItem -LiteralPath $Destination -Force | Where-Object { $_.Name -ne "settings.json" } |
            ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force }
    } else {
        New-Item -ItemType Directory -Force -Path $Destination | Out-Null
    }
    $StandaloneSource = Join-Path $BuildRoot -ChildPath "run_twisted_mirror.dist"
    # Never publish a stale build-directory preferences file.
    Get-ChildItem -LiteralPath $StandaloneSource -Force | Where-Object { $_.Name -ne "settings.json" } |
        ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $Destination -Recurse -Force }
    $PublishedExe = Join-Path $Destination "TwistedMirror.exe"
} else {
    $PublishedExe = Join-Path $ReleaseRoot "TwistedMirror.exe"
    Copy-Item -LiteralPath $BuiltExe -Destination $PublishedExe -Force
}
if (-not (Test-Path -LiteralPath $PublishedExe -PathType Leaf)) {
    throw "Published executable was not found after copying: $PublishedExe"
}
$HashResult = Get-FileHash -LiteralPath $PublishedExe -Algorithm SHA256 -ErrorAction Stop
if ($null -eq $HashResult -or [string]::IsNullOrWhiteSpace($HashResult.Hash)) {
    throw "Unable to calculate SHA-256 for the published executable: $PublishedExe"
}
$Hash = $HashResult.Hash.ToLowerInvariant()
$ChecksumPath = "${PublishedExe}.sha256"
Set-Content -LiteralPath $ChecksumPath -Encoding ASCII -Value "$Hash  $([IO.Path]::GetFileName($PublishedExe))"
Write-Host "Built: $PublishedExe"
Write-Host "Build complete. The published executable runs offline and needs no Python installation."
