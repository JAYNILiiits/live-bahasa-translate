<#
 One-command launcher: starts the caption service, a public HTTPS link, and prints one link per person.
   start.bat                          (you only)
   start.bat -Viewers "Vidya,Rahul"   (one link each)
   start.bat -Model turbo             (bigger, slower ASR model)
   start.bat -AsrModel kesavamas/whisper-small-id   (Indonesian fine-tuned Whisper; converted on first run)
   start.bat -Device "Speakers"       (capture the loopback whose name contains this; see: python live_translate.py --list)
   start.bat -Beam 1                  (fastest; default 3 is more accurate)
   start.bat -Capture loopback        (call audio only; default 'both' = call audio + your microphone)
   start.bat -CartUrl "<Teams CART link>"   (also post captions into the Teams meeting)
   start.bat -LocalOnly               (no public link; this laptop only)
 Every start makes NEW tokens and invalidates the old ones.
#>
param(
    [string]$Viewers = "",
    [ValidateSet("light", "turbo")][string]$Model = "light",
    [string]$CartUrl = "",
    [ValidateSet("both", "loopback", "mic")][string]$Capture = "both",
    [string]$AsrModel = "",
    [string]$Device = "",
    [int]$Beam = 3,
    [switch]$LocalOnly
)
$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot
$port = 8780

function Fail($msg) { Write-Host "`nERROR: $msg" -ForegroundColor Red; Read-Host "Press Enter to close"; exit 1 }
function Up($url) { try { (Invoke-WebRequest -Uri $url -UseBasicParsing -TimeoutSec 2).StatusCode -eq 200 } catch { $false } }

if (-not (Get-Command python -ErrorAction SilentlyContinue)) { Fail "Python not found. Install Python and tick 'Add to PATH'." }
if (Up "http://127.0.0.1:$port/") { Fail "A caption service is already running on port $port. Close its window first." }

Write-Host "Checking packages..." -ForegroundColor Cyan
& python -c "import websockets, silero_vad, faster_whisper, ctranslate2, transformers, sentencepiece, pyaudiowpatch, numpy, scipy" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing required packages (first run only, a few minutes)..." -ForegroundColor Cyan
    & python -m pip install -r (Join-Path $PSScriptRoot "requirements.txt")
}

$cf = $null
if (-not $LocalOnly) {
    $cmd = Get-Command cloudflared -ErrorAction SilentlyContinue
    if (-not $cmd) {
        Write-Host "Installing cloudflared (public link tool)..." -ForegroundColor Cyan
        winget install --id Cloudflare.cloudflared -e --accept-package-agreements --accept-source-agreements
        $cmd = Get-Command cloudflared -ErrorAction SilentlyContinue
        if (-not $cmd) { Fail "cloudflared was installed but is not on PATH yet. Close this window, run start.bat again." }
    }
    $cf = $cmd.Source
}

# fresh tokens every run
$lines = & python service.py "--new-session=$Viewers"
$people = @()
foreach ($l in $lines) {
    if ($l -match '^(admin|viewer)\|([^|]*)\|(.+)$') {
        $people += [pscustomobject]@{ Role = $Matches[1]; Name = $Matches[2]; Token = $Matches[3].Trim() }
    }
}
if ($people.Count -eq 0) { Fail "Could not create access tokens." }
$admin = $people | Where-Object { $_.Role -eq "admin" } | Select-Object -First 1

# service (own window: shows the captions as they are produced)
$svcArgs = @("service.py", "--capture", $Capture)
if ($Model -eq "light") { $svcArgs += @("--preset", "light") }
else { $svcArgs += @("--interim-asr", "small") }   # turbo for final captions, small for the live grey line
if ($AsrModel) { $svcArgs += @("--asr-model", $AsrModel) }
if ($Device) { $svcArgs += @("--device", "`"$Device`"") }
$svcArgs += @("--beam", "$Beam")
if ($CartUrl) { $svcArgs += @("--cart-url", "`"$CartUrl`"") }
Write-Host "Starting caption service (model loading takes up to a minute)..." -ForegroundColor Cyan
$flag = Join-Path $env:TEMP "lbt_dead.flag"
Remove-Item $flag -ErrorAction SilentlyContinue
$argStr = ($svcArgs | ForEach-Object { if ($_ -match '\s' -and $_ -notmatch '^"') { "`"$_`"" } else { $_ } }) -join " "
$bat = Join-Path $env:TEMP "lbt_run_service.bat"
@("@echo off", "cd /d `"$PSScriptRoot`"", "python $argStr", "echo x > `"$flag`"", "echo.",
  "echo SERVICE STOPPED. Read the error above, then press a key to close.", "pause") | Set-Content -Path $bat -Encoding ASCII
# own window; it stays open after a crash so the error can be read
$svc = Start-Process -FilePath "cmd.exe" -ArgumentList @("/c", "`"$bat`"") -PassThru
$tun = $null
try {
    $ready = $false
    for ($i = 0; $i -lt 120; $i++) {
        if ($svc.HasExited -or (Test-Path $flag)) { Fail "The caption service stopped. Read its window for the error (often: GPU out of memory, try -Model light)." }
        if (Up "http://127.0.0.1:$port/") { $ready = $true; break }
        Start-Sleep -Seconds 2
    }
    if (-not $ready) { Fail "The service did not start within 4 minutes." }

    $base = $null
    if ($cf) {
        Write-Host "Opening public link..." -ForegroundColor Cyan
        $log = Join-Path $env:TEMP "cf_tunnel.log"
        Remove-Item $log -ErrorAction SilentlyContinue
        $tun = Start-Process -FilePath $cf -ArgumentList @("tunnel", "--url", "http://localhost:$port") `
            -RedirectStandardError $log -WindowStyle Hidden -PassThru
        for ($i = 0; $i -lt 40 -and -not $base; $i++) {
            Start-Sleep -Seconds 1
            try {
                $txt = Get-Content $log -Raw -ErrorAction Stop
                if ($txt -match 'https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com') { $base = $Matches[0] }
            } catch { }
        }
        if (-not $base) { Write-Host "Could not get a public link; continuing on this laptop only." -ForegroundColor Yellow }
    }

    if ($base) { Set-Content -Path (Join-Path $PSScriptRoot "public_url.txt") -Value $base -Encoding ASCII }
    $out = @()
    $out += "Admin (you, this laptop):  http://127.0.0.1:$port/?token=$($admin.Token)"
    foreach ($p in ($people | Where-Object { $_.Role -eq "viewer" })) {
        if ($base) { $out += "$($p.Name):  $base/?token=$($p.Token)" }
        else { $out += "$($p.Name) (same network only):  http://<this-laptop-ip>:$port/?token=$($p.Token)" }
    }
    $out | Set-Content -Path (Join-Path $PSScriptRoot "links.txt") -Encoding UTF8
    Write-Host ""
    Write-Host "=============== READY ===============" -ForegroundColor Green
    $out | ForEach-Object { Write-Host $_ }
    Write-Host "(also saved in links.txt - it holds live tokens, do not share the file)"
    Write-Host "Share only the viewer links. Keep the Admin link to yourself. On the Admin page you can add people and give each a private link." -ForegroundColor Yellow
    Write-Host "Play the call / a Bahasa video through the speakers; captions appear on the pages."
    Write-Host "======================================"
    Start-Process "http://127.0.0.1:$port/?token=$($admin.Token)"
    Read-Host "`nPress Enter here to STOP everything"
}
finally {
    if ($tun -and -not $tun.HasExited) { Stop-Process -Id $tun.Id -Force -ErrorAction SilentlyContinue }
    if ($svc) { & taskkill /PID $svc.Id /T /F 2>$null | Out-Null }
    Remove-Item (Join-Path $PSScriptRoot "public_url.txt") -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $PSScriptRoot "links.txt") -ErrorAction SilentlyContinue
    Write-Host "Stopped. All links are now dead." -ForegroundColor Cyan
}
