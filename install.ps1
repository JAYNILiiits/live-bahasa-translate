# One-paste installer + launcher. Downloads this repo, unpacks it, and starts the desktop captioner.
$ErrorActionPreference = "Stop"
$dir = Join-Path $env:USERPROFILE "live-bahasa-translate"
$zip = Join-Path $env:TEMP "lbt.zip"
$tmp = Join-Path $env:TEMP "lbt_unpack"

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    Write-Host "Python not found. Installing Python 3.12..."
    winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
    Write-Host "Python installed. Close this window, open a new PowerShell and paste the command again."
    return
}

Write-Host "Downloading latest version..."
Invoke-WebRequest "https://github.com/JAYNILiiits/live-bahasa-translate/archive/refs/heads/main.zip" -OutFile $zip
if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
Expand-Archive $zip $tmp -Force
New-Item -ItemType Directory -Force -Path $dir | Out-Null
Copy-Item (Join-Path $tmp "live-bahasa-translate-main\*") $dir -Recurse -Force
Set-Location $dir
Write-Host "Starting (first run installs packages and downloads models, then it is fast)..."
$model = "light"
try {
    $mb = [int](& nvidia-smi --query-gpu=memory.total --format=csv,noheader,nounits 2>$null | Select-Object -First 1)
    if ($mb -ge 6000) { $model = "turbo" }
    Write-Host "GPU memory: $mb MB -> model: $model"
} catch { Write-Host "No NVIDIA GPU detected: using the light model (CPU is slower)." }
& .\start.bat -Model $model @args
