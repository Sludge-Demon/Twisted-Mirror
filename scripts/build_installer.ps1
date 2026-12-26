param(
    [switch]$ReuseStandalone,
    [string]$MakeNsisPath
)

$ErrorActionPreference = 'Stop'
$ScriptPath = $PSCommandPath
if ([string]::IsNullOrWhiteSpace($ScriptPath)) { $ScriptPath = $MyInvocation.MyCommand.Path }
$ScriptDir = [IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($ScriptPath))
$Root = [IO.Path]::GetFullPath((Join-Path $ScriptDir '..'))
if (-not (Test-Path -LiteralPath (Join-Path $Root 'pyproject.toml') -PathType Leaf)) {
    throw "Invalid project location: $Root"
}
# Discover NSIS before spending time building the standalone executable.
if ([string]::IsNullOrWhiteSpace($MakeNsisPath)) {
    $cmd = Get-Command makensis.exe -ErrorAction SilentlyContinue
    if ($cmd) { $MakeNsisPath = $cmd.Source }
    if ([string]::IsNullOrWhiteSpace($MakeNsisPath)) {
        foreach ($base in @(${env:ProgramFiles(x86)}, $env:ProgramFiles)) {
            if ($base) {
                $candidate = Join-Path $base 'NSIS\makensis.exe'
                if (Test-Path -LiteralPath $candidate -PathType Leaf) { $MakeNsisPath = $candidate; break }
            }
        }
    }
}
if (-not $MakeNsisPath -or -not (Test-Path -LiteralPath $MakeNsisPath -PathType Leaf)) {
    throw 'NSIS 3 makensis.exe was not found. Install NSIS on the build PC or pass -MakeNsisPath "C:\path\makensis.exe". No NSIS is needed on the target PC.'
}
$MakeNsisPath = [IO.Path]::GetFullPath($MakeNsisPath)

function Invoke-Native {
    param([string]$Command, [string[]]$Arguments)
    $prev = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        & $Command @Arguments
        $code = $LASTEXITCODE
    } finally { $ErrorActionPreference = $prev }
    if ($code -ne 0) { throw "Command failed (exit $code): $Command" }
}
$Release = Join-Path $Root 'release\windows-x64'
$Dist = Join-Path $Release 'TwistedMirror.dist'
$Python = Join-Path $Root '.venv-build\Scripts\python.exe'
if (-not $ReuseStandalone) {
    Write-Host '[1/4] Building the existing Nuitka standalone distribution'
    Invoke-Native -Command 'powershell.exe' -Arguments @('-NoLogo','-NoProfile','-ExecutionPolicy','Bypass','-File',(Join-Path $ScriptDir 'build_windows.ps1'),'-Standalone')
} else {
    Write-Host '[1/4] Reusing explicitly selected standalone artifact'
}
if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw 'The build virtual environment is required for payload validation and exact dependency notices. Run build_windows.bat -Standalone first.'
}
$env:PYTHONPATH = Join-Path $Root 'src'
$Version = (& $Python -c 'from twisted_mirror.constants import APP_VERSION; print(APP_VERSION)' | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $Version -notmatch '^\d+\.\d+\.\d+$') {
    throw "Could not read application version: $Version"
}
$Exe = Join-Path $Dist 'TwistedMirror.exe'
$ChecksumPath = "$Exe.sha256"
if (-not (Test-Path -LiteralPath $Exe -PathType Leaf) -or -not (Test-Path -LiteralPath $ChecksumPath -PathType Leaf)) {
    throw 'Missing standalone executable or builder-generated SHA-256. Run the standalone build first; a one-file build is not an installer payload.'
}
$Expected = (Get-Content -LiteralPath $ChecksumPath -Raw).Trim()
if ($Expected -notmatch '^([0-9a-fA-F]{64})\s+TwistedMirror\.exe$') { throw 'Malformed standalone executable checksum.' }
$Digest = $Matches[1].ToLowerInvariant()
$Actual = (Get-FileHash -LiteralPath $Exe -Algorithm SHA256).Hash.ToLowerInvariant()
if ($Actual -ne $Digest) { throw 'Standalone executable checksum mismatch; rebuild the distribution.' }

Write-Host '[2/4] Checking standalone version, GUI and complete payload'
$RuntimeVersion = (& $Exe --cli --version | Out-String).Trim()
if ($LASTEXITCODE -ne 0 -or $RuntimeVersion -notmatch ('(^|\s)' + [regex]::Escape($Version) + '$')) {
    throw "Standalone executable does not report version $Version (reported '$RuntimeVersion'); rebuild."
}
$Scratch = Join-Path ([IO.Path]::GetTempPath()) ('TwistedMirror-setup-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $Scratch | Out-Null
$PreviousAppData = $env:APPDATA
try {
    $Smoke = Join-Path $Scratch 'smoke-appdata'
    New-Item -ItemType Directory -Path $Smoke | Out-Null
    $env:APPDATA = $Smoke
    Invoke-Native -Command $Exe -Arguments @('--smoke-test')
    $Stage = Join-Path $Scratch 'stage'
    Invoke-Native -Command $Python -Arguments @(
        (Join-Path $Root 'installer\prepare_payload.py'),
        '--dist',$Dist,'--stage',$Stage,'--project',$Root,'--version',$Version,'--sha256',$Digest
    )
    Write-Host '[3/4] Compiling offline x64 setup'
    $Name = "TwistedMirror-$Version-Setup-x64.exe"
    $Setup = Join-Path $Scratch $Name
    $Include = Join-Path $Stage 'payload.nsh'
    $Icon = Join-Path $Root 'src\twisted_mirror\assets\twisted-mirror.ico'
    $Nsi = Join-Path $Root 'installer\TwistedMirror.nsi'
    Invoke-Native -Command $MakeNsisPath -Arguments @(
        '/V2', "/DPAYLOAD_INCLUDE=$Include", "/DSETUP_OUTPUT=$Setup", "/DSETUP_ICON=$Icon", $Nsi
    )
    if (-not (Test-Path -LiteralPath $Setup -PathType Leaf)) { throw 'NSIS did not produce setup executable.' }
    $InstallerVersion = [Diagnostics.FileVersionInfo]::GetVersionInfo($Setup).ProductVersion
    if ($InstallerVersion -ne $Version -and $InstallerVersion -ne "$Version.0") {
        throw "Setup version resource mismatch (reported '$InstallerVersion', expected '$Version')."
    }
    Write-Host '[4/4] Publishing setup and checksum'
    $Output = Join-Path $Release $Name
    Copy-Item -LiteralPath $Setup -Destination $Output -Force
    $SetupHash = (Get-FileHash -LiteralPath $Output -Algorithm SHA256).Hash.ToLowerInvariant()
    Set-Content -LiteralPath "$Output.sha256" -Encoding ASCII -Value "$SetupHash  $Name"
    Write-Host "Built: $Output"
    Write-Host 'The installer contains the complete standalone distribution and runs offline.'
} finally {
    if ($null -eq $PreviousAppData) { Remove-Item Env:APPDATA -ErrorAction SilentlyContinue }
    else { $env:APPDATA = $PreviousAppData }
    # This directory was created above with a unique random name. It is
    # build staging only, never the chosen application installation folder.
    Remove-Item -LiteralPath $Scratch -Recurse -Force -ErrorAction SilentlyContinue
}
