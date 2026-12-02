# Run in PowerShell from this folder:   .\setup_build1.ps1
# Creates .venv with a supported Python and installs everything for Build 1.
$py = $null
foreach ($v in "3.12", "3.11", "3.13") {
    py "-$v" -c "import sys" 2>$null
    if ($LASTEXITCODE -eq 0) { $py = $v; break }
}
if (-not $py) {
    Write-Host "No Python 3.11-3.13 found. Install one first:  winget install Python.Python.3.12"
    exit 1
}
Write-Host "Using Python $py"
py "-$py" -m venv .venv
if ($LASTEXITCODE -ne 0) { exit 1 }
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { Write-Host "Install failed; send me the last 20 lines."; exit 1 }
Write-Host ""
Write-Host "Done. Next:"
Write-Host "  .\.venv\Scripts\Activate.ps1"
Write-Host "  python live_translate.py --list"
Write-Host "  python live_translate.py --file samples\clip.wav"
