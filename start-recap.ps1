[CmdletBinding()]
param(
    [string]$Config = 'recap.toml',
    [switch]$EditConfig,
    [switch]$Plan,
    [switch]$Dashboard
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot
if (!(Test-Path -LiteralPath $Config -PathType Leaf)) {
    throw "Config file not found: $Config"
}
$configFile = (Resolve-Path -LiteralPath $Config).ProviderPath
if ($EditConfig) {
    Write-Host 'Paste the series links into the config. Save and close the editor to continue.'
    Start-Process -FilePath 'notepad.exe' -ArgumentList ('"' + $configFile + '"') -Wait
}

# Prefer this project's existing environment, then an installed Python.
$venv = Join-Path $PSScriptRoot '.venv'
$projectPython = Join-Path $venv 'Scripts\python.exe'
$pythonExe = $null
$pythonArgs = @()
foreach ($candidate in @($projectPython, 'python.exe', 'py.exe')) {
    $command = Get-Command -Name $candidate -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
    if (!$command) { continue }
    if ($command.Source -like '*\Microsoft\WindowsApps\python.exe') { continue }
    $prefix = @()
    if ($candidate -eq 'py.exe') { $prefix = @('-3') }
    & $command.Source @prefix -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'
    if ($LASTEXITCODE -eq 0) {
        $pythonExe = $command.Source
        $pythonArgs = $prefix
        break
    }
}
if (!$pythonExe) {
    throw 'Install Python 3.11 or newer, then reopen this launcher. Windows command: winget install --id Python.Python.3.12 --exact'
}

if (!$Plan) {
    foreach ($tool in @('ffmpeg.exe', 'ffprobe.exe')) {
        if (!(Get-Command $tool -CommandType Application -ErrorAction SilentlyContinue)) {
            throw 'Install FFmpeg, then reopen this launcher. Windows command: winget install --id Gyan.FFmpeg --exact'
        }
    }
}

$checkPackages = @'
import importlib
import importlib.metadata as metadata
from pathlib import Path
from pip._vendor.packaging.requirements import Requirement
modules = {"Pillow": "PIL", "beautifulsoup4": "bs4", "google-auth": "google.auth"}
try:
    for line in Path("requirements.txt").read_text().splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            req = Requirement(line)
            if metadata.version(req.name) not in req.specifier:
                raise ValueError(req.name)
            importlib.import_module(modules.get(req.name, req.name))
except (ImportError, OSError, ValueError, metadata.PackageNotFoundError):
    raise SystemExit(1)
'@
# Use stdin for multiline Python so Windows PowerShell preserves quotes.
$checkPackages | & $pythonExe @pythonArgs -
if ($LASTEXITCODE -ne 0) {
    Write-Host 'Preparing the project Python environment.'
    if (!(Test-Path -LiteralPath $projectPython)) {
        & $pythonExe @pythonArgs -m venv $venv
        if ($LASTEXITCODE -ne 0) { throw 'Creating the project environment failed.' }
    }
    $pythonExe = $projectPython
    $pythonArgs = @()
    & $pythonExe -m pip install -r (Join-Path $PSScriptRoot 'requirements.txt')
    if ($LASTEXITCODE -ne 0) { throw 'Installing the project packages failed.' }
}

if ($Dashboard) {
    & $pythonExe @pythonArgs -m recap.desktop
} elseif ($Plan) {
    & $pythonExe @pythonArgs -m recap series --config $configFile --plan
} else {
    & $pythonExe @pythonArgs -m recap.credentials run --config $configFile
}
exit $LASTEXITCODE
