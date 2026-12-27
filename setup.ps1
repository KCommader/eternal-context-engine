# Eternal Context Engine (ECE): setup for Windows. Run once after downloading:
#   powershell -ExecutionPolicy Bypass -File setup.ps1
$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$python = if ($env:PYTHON) { $env:PYTHON } else { "python" }
$py = Join-Path $root ".venv\Scripts\python.exe"

if (-not (Test-Path $py)) {
    Write-Host "[1/2] Creating the Python environment..."
    & $python -m venv (Join-Path $root ".venv")
    if ($LASTEXITCODE -ne 0) { throw "Python 3.11 or newer is needed: https://www.python.org/downloads/" }
}
& $py -m pip install --quiet --upgrade pip
& $py -m pip install --quiet -r (Join-Path $root "engine\requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "The installation of the Python packages failed. See the message above." }

Write-Host "[2/2] Creating your vault files..."
foreach ($dir in "Core", "Archive", "Knowledge", "Skills") {
    New-Item -ItemType Directory -Force (Join-Path $root "vault\$dir") | Out-Null
}
foreach ($dir in "Core", "Archive") {
    Get-ChildItem (Join-Path $root "vault\$dir") -Filter "*.example" | ForEach-Object {
        $target = $_.FullName -replace "\.example$", ""
        if (-not (Test-Path $target)) { Copy-Item $_.FullName $target }
    }
}

& $py (Join-Path $root "engine\omniscience.py") install-app

Write-Host ""
Write-Host "Setup complete. Open ECE with its icon in the Start menu, or with:"
Write-Host "  .venv\Scripts\python engine\omniscience.py app"
