<#
 One-command launcher: caption service + public HTTPS link + one private link per person.
   start.bat                              auto: picks the model profile that fits your GPU
   start.bat -Profile accurate            cpu | lite | balanced | accurate | pro | max   (see: python profiles.py)
   start.bat -Viewers "Vidya,Rahul"       one private link each (you can add more later on the Admin page)
   start.bat -Capture loopback            call audio only (default 'both' = call audio + your microphone)
   start.bat -Device "Speakers"           capture the loopback whose name contains this
   start.bat -AsrModel kesavamas/whisper-small-id   use another Whisper model for speech
   start.bat -CartUrl "<Teams CART link>" also post captions into the Teams meeting
   start.bat -Commercial                  company use: swaps the non-commercial NLLB translator for Opus-MT (Apache-2.0)
   start.bat -LocalOnly                   no public link, this PC only
   start.bat -Lan                         no public link, reachable from the same Wi-Fi/LAN
 Every start creates NEW links; old ones stop working.
#>
param(
    [string]$Viewers = "",
    [string]$Profile = "auto",
    [string]$Model = "",
    [string]$CartUrl = "",
    [ValidateSet("both", "loopback", "mic")][string]$Capture = "both",
    [string]$AsrModel = "",
    [string]$Device = "",
    [int]$Beam = 0,
    [int]$Port = 8780,
    [switch]$Commercial,
    [switch]$LocalOnly,
    [switch]$Lan
)
$ErrorActionPreference = "Continue"
Set-Location -Path $PSScriptRoot
$env:PYTHONIOENCODING = "utf-8"
$env:HF_HUB_DISABLE_SYMLINKS_WARNING = "1"
if ($Model -eq "light") { $Profile = "balanced" }
if ($Model -eq "turbo") { $Profile = "accurate" }

function Fail($msg) { Write-Host "`nERROR: $msg" -ForegroundColor Red; Read-Host "Press Enter to close"; exit 1 }
function Get-Json($url) { try { Invoke-RestMethod -Uri $url -TimeoutSec 3 } catch { $null } }
function Port-Free($p) {
    try { $l = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $p); $l.Start(); $l.Stop(); $true } catch { $false }
}

# ---- python + packages -------------------------------------------------------------------------
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { Fail "Python not found. Install Python 3.11 or 3.12 and tick 'Add to PATH'." }
Write-Host "Checking packages..." -ForegroundColor Cyan
& python -c "import websockets, silero_vad, faster_whisper, ctranslate2, transformers, sentencepiece, pyaudiowpatch, numpy, scipy" 2>$null
if ($LASTEXITCODE -ne 0) {
    Write-Host "Installing required packages (first run only, a few minutes)..." -ForegroundColor Cyan
    & python -m pip install -r (Join-Path $PSScriptRoot "requirements.txt")
    if ($LASTEXITCODE -ne 0) { Fail "Package install failed. Scroll up for the reason (Python 3.14 often lacks wheels: use Python 3.11 or 3.12)." }
}

# ---- port ---------------------------------------------------------------------------------------
$old = Get-Json "http://127.0.0.1:$Port/api/health"
if ($old) { Fail "A caption service is already running on port $Port. Close its window first." }
for ($i = 0; $i -lt 20 -and -not (Port-Free $Port); $i++) { $Port++ }

# ---- cloudflared (public link) -----------------------------------------------------------------
$cf = $null
if (-not $LocalOnly -and -not $Lan) {
    $cmd = Get-Command cloudflared -ErrorAction SilentlyContinue
    if ($cmd) { $cf = $cmd.Source }
    else {
        $local = Join-Path $PSScriptRoot "tools\cloudflared.exe"
        if (-not (Test-Path $local)) {
            Write-Host "Downloading cloudflared (public link tool, one time)..." -ForegroundColor Cyan
            New-Item -ItemType Directory -Force -Path (Split-Path $local) | Out-Null
            try {
                [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
                Invoke-WebRequest -UseBasicParsing -Uri "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe" -OutFile $local
            } catch { Remove-Item $local -ErrorAction SilentlyContinue }
        }
        if (Test-Path $local) { $cf = $local }
        else { Write-Host "Could not get cloudflared; continuing on this PC only (check your internet / proxy)." -ForegroundColor Yellow }
    }
}

# ---- fresh access links -------------------------------------------------------------------------
$lines = & python service.py "--new-session=$Viewers"
$people = @()
foreach ($l in $lines) {
    if ($l -match '^(admin|viewer)\|([^|]*)\|(.+)$') {
        $people += [pscustomobject]@{ Role = $Matches[1]; Name = $Matches[2]; Token = $Matches[3].Trim() }
    }
}
if ($people.Count -eq 0) { Fail "Could not create access tokens." }
$admin = $people | Where-Object { $_.Role -eq "admin" } | Select-Object -First 1

# ---- service (own window: shows captions and any error) ------------------------------------------
$svcArgs = @("service.py", "--capture", $Capture, "--profile", $Profile, "--web-port", "$Port")
if ($Lan) { $svcArgs += @("--host", "0.0.0.0") }
if ($Commercial) { $svcArgs += @("--mt", "opus") }
if ($AsrModel) { $svcArgs += @("--asr-model", $AsrModel) }
if ($Device) { $svcArgs += @("--device", "`"$Device`"") }
if ($Beam -gt 0) { $svcArgs += @("--beam", "$Beam") }
if ($CartUrl) { $svcArgs += @("--cart-url", "`"$CartUrl`"") }
$flag = Join-Path $env:TEMP "lbt_dead.flag"
Remove-Item $flag -ErrorAction SilentlyContinue
$bat = Join-Path $env:TEMP "lbt_run_service.bat"
@("@echo off", "chcp 65001 >nul", "cd /d `"$PSScriptRoot`"", "python $($svcArgs -join ' ')", "echo x > `"$flag`"", "echo.",
  "echo SERVICE STOPPED. Read the error above, then press a key to close.", "pause") | Set-Content -Path $bat -Encoding ASCII
Write-Host "Starting caption service..." -ForegroundColor Cyan
$svc = Start-Process -FilePath "cmd.exe" -ArgumentList @("/c", "`"$bat`"") -PassThru
$tun = $null
try {
    # 1) web server (comes up in seconds; models load afterwards)
    $up = $false
    for ($i = 0; $i -lt 60; $i++) {
        if ($svc.HasExited -or (Test-Path $flag)) { Fail "The caption service stopped. Read its window for the error." }
        if (Get-Json "http://127.0.0.1:$Port/api/health") { $up = $true; break }
        Start-Sleep -Seconds 1
    }
    if (-not $up) { Fail "The web server did not start in 60 s. Read the service window for the error." }

    # 2) public link (started now, in parallel with model loading)
    $base = $null
    if ($cf) {
        Write-Host "Opening public link..." -ForegroundColor Cyan
        foreach ($proto in @("http2", "quic")) {
            if ($base) { break }
            $log = Join-Path $env:TEMP "cf_tunnel.log"
            Remove-Item $log -ErrorAction SilentlyContinue
            $tun = Start-Process -FilePath $cf -ArgumentList @("tunnel", "--no-autoupdate", "--protocol", $proto, "--url", "http://127.0.0.1:$Port") `
                -RedirectStandardError $log -WindowStyle Hidden -PassThru
            for ($i = 0; $i -lt 30 -and -not $base; $i++) {
                Start-Sleep -Seconds 1
                try {
                    $txt = Get-Content $log -Raw -ErrorAction Stop
                    if ($txt -match 'https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com') { $base = $Matches[0] }
                } catch { }
            }
            if (-not $base -and $tun -and -not $tun.HasExited) { Stop-Process -Id $tun.Id -Force -ErrorAction SilentlyContinue }
        }
        if ($base) {
            $ok = $false
            for ($i = 0; $i -lt 15 -and -not $ok; $i++) {   # a new tunnel needs a few seconds before it answers
                if (Get-Json "$base/api/health") { $ok = $true } else { Start-Sleep -Seconds 2 }
            }
            if (-not $ok) { Write-Host "(This PC cannot open the public link yet; other people usually can. Test it from your phone.)" -ForegroundColor Yellow }
        } else {
            Write-Host "Could not open a public link (network blocks it?). Use -Lan for same-Wi-Fi sharing. Continuing on this PC only." -ForegroundColor Yellow
        }
    }
    if ($base) { Set-Content -Path (Join-Path $PSScriptRoot "public_url.txt") -Value $base -Encoding ASCII }

    # 3) links
    $lanIp = $null
    if ($Lan) { $lanIp = (Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object { $_.IPAddress -notmatch '^(127|169)\.' } | Select-Object -First 1).IPAddress }
    $out = @("Admin (you, this PC):  http://127.0.0.1:$Port/?token=$($admin.Token)")
    foreach ($p in ($people | Where-Object { $_.Role -eq "viewer" })) {
        if ($base) { $out += "$($p.Name):  $base/?token=$($p.Token)" }
        elseif ($lanIp) { $out += "$($p.Name) (same network):  http://${lanIp}:$Port/?token=$($p.Token)" }
        else { $out += "$($p.Name) (this PC only):  http://127.0.0.1:$Port/?token=$($p.Token)" }
    }
    $out | Set-Content -Path (Join-Path $PSScriptRoot "links.txt") -Encoding UTF8
    Start-Process "http://127.0.0.1:$Port/?token=$($admin.Token)"

    # 4) wait for the models, with progress
    Write-Host "`nLoading models (first run downloads them; later starts take seconds)." -ForegroundColor Cyan
    Write-Host "Progress is also shown on the Admin page that just opened.`n"
    $last = ""; $t0 = Get-Date
    while ($true) {
        if ($svc.HasExited -or (Test-Path $flag)) { Fail "The caption service stopped while loading. Read its window for the error." }
        $s = Get-Json "http://127.0.0.1:$Port/api/status"
        if ($s) {
            if ($s.error) { Fail "Models did not load: $($s.error)" }
            if ($s.ready) { break }
            $line = "  $($s.stage)  |  $([int]((Get-Date) - $t0).TotalSeconds) s  |  $($s.downloaded_mb) MB downloaded"
            if ($line -ne $last) { Write-Host $line; $last = $line }
        }
        if (((Get-Date) - $t0).TotalMinutes -gt 45) { Fail "Models took over 45 minutes. Check your internet connection and try again." }
        Start-Sleep -Seconds 3
    }

    Write-Host ""
    Write-Host "=============== READY ===============" -ForegroundColor Green
    $out | ForEach-Object { Write-Host $_ }
    Write-Host "(also saved in links.txt, which holds live links; do not share the file)"
    Write-Host "Share only the viewer links. Keep the Admin link to yourself. Add people and pick the model profile on the Admin page." -ForegroundColor Yellow
    Write-Host "Play the call / a Bahasa video through the speakers; captions appear on the pages."
    Write-Host "======================================"
    Read-Host "`nPress Enter here to STOP everything"
}
finally {
    if ($tun -and -not $tun.HasExited) { Stop-Process -Id $tun.Id -Force -ErrorAction SilentlyContinue }
    if ($svc) { & taskkill /PID $svc.Id /T /F 2>$null | Out-Null }
    Remove-Item (Join-Path $PSScriptRoot "public_url.txt") -ErrorAction SilentlyContinue
    Remove-Item (Join-Path $PSScriptRoot "links.txt") -ErrorAction SilentlyContinue
    Write-Host "Stopped. All links are now dead." -ForegroundColor Cyan
}
