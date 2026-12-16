<#
.SYNOPSIS
    Packages Windfall into a standalone Windows directory bundle using PyInstaller.
.PARAMETER IncludeWhisper
    Include heavy local faster-whisper / onnxruntime / ctranslate2 wheels inside the frozen bundle.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts/build_exe.ps1
#>
param(
    [switch]$IncludeWhisper
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root ".venv\Scripts\python.exe"

if (-not (Test-Path $Py)) {
    throw "Virtual environment not found at $Py. Run: python -m venv .venv; pip install -e '.[ui]'"
}

& $Py -m PyInstaller --version 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing PyInstaller into .venv..."
    & $Py -m pip install pyinstaller
}

$Excludes = @("pytest", "ruff")
if (-not $IncludeWhisper) {
    $Excludes += @("faster_whisper", "ctranslate2", "onnxruntime", "av", "huggingface_hub", "tokenizers")
}

$PyArgs = @(
    "-m", "PyInstaller",
    "--noconfirm",
    "--clean",
    "--windowed",
    "--name", "Windfall",
    "--distpath", (Join-Path $Root "dist"),
    "--workpath", (Join-Path $Root "build"),
    "--specpath", (Join-Path $Root "build"),
    "--paths", (Join-Path $Root "src"),
    "--hidden-import", "comtypes.gen",
    "--hidden-import", "windfall.cli"
)
foreach ($ex in $Excludes) {
    $PyArgs += @("--exclude-module", $ex)
}
$PyArgs += (Join-Path $Root "scripts\windfall_gui_entry.py")

& $Py @PyArgs

if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller build failed with exit code $LASTEXITCODE"
}

Write-Host "Build complete: $(Join-Path $Root 'dist\Windfall\Windfall.exe')"
