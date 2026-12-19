<#
.SYNOPSIS
    Builds dist\Windfall\Windfall.exe and packages a single-file dist\WindfallSetup.exe Windows Installer.
.EXAMPLE
    powershell -ExecutionPolicy Bypass -File scripts/build_installer.ps1
#>
param(
    [switch]$IncludeWhisper
)

$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root ".venv\Scripts\python.exe"
$IconPath = Join-Path $Root "assets\windfall.ico"
$AppDir = Join-Path $Root "dist\Windfall"
$PayloadZip = Join-Path $Root "build\payload.zip"

# 1. Build standalone Windfall.exe folder bundle
if ($IncludeWhisper) {
    & powershell -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "build_exe.ps1") -IncludeWhisper
} else {
    & powershell -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "build_exe.ps1")
}
if ($LASTEXITCODE -ne 0) {
    throw "build_exe.ps1 failed ($LASTEXITCODE)"
}

# 2. Compress dist\Windfall\* into build\payload.zip using Python zipfile
Write-Host "Compressing application payload into $PayloadZip..."
& $Py -c "import pathlib, zipfile
src = pathlib.Path(r'$AppDir')
dst = pathlib.Path(r'$PayloadZip')
dst.parent.mkdir(parents=True, exist_ok=True)
with zipfile.ZipFile(dst, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
    for p in src.rglob('*'):
        if p.is_file():
            zf.write(p, p.relative_to(src))"
if ($LASTEXITCODE -ne 0) {
    throw "Failed to create payload.zip"
}

# 3. Compile single-file dist\WindfallSetup.exe GUI installer
Write-Host "Compiling single-file WindfallSetup.exe installer..."
& $Py -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --windowed `
    --name "WindfallSetup" `
    --icon $IconPath `
    --add-data "$PayloadZip;." `
    --add-data "$IconPath;." `
    --distpath (Join-Path $Root "dist") `
    --workpath (Join-Path $Root "build\installer_work") `
    --specpath (Join-Path $Root "build") `
    --exclude-module "pytest" `
    --exclude-module "ruff" `
    --exclude-module "faster_whisper" `
    --exclude-module "ctranslate2" `
    --exclude-module "onnxruntime" `
    --exclude-module "av" `
    --exclude-module "huggingface_hub" `
    --exclude-module "mcp" `
    --exclude-module "httpx" `
    --exclude-module "mss" `
    --exclude-module "PIL" `
    --exclude-module "numpy" `
    --exclude-module "sounddevice" `
    (Join-Path $Root "scripts\installer_app.py")

if ($LASTEXITCODE -ne 0) {
    throw "WindfallSetup.exe build failed ($LASTEXITCODE)"
}

Write-Host "Installer ready: $(Join-Path $Root 'dist\WindfallSetup.exe')"
