<#
 Removes everything this project put on the PC: the folder, downloaded models, helper tools and its Python packages.
 One paste:  irm https://raw.githubusercontent.com/JAYNILiiits/live-bahasa-translate/main/uninstall.ps1 | iex
 Or inside the folder:  .\uninstall.ps1        (add -Yes to skip the question)
 Does not touch Python itself, torch, transformers, numpy or scipy (other programs may use them).
#>
param([switch]$Yes)
$ErrorActionPreference = "SilentlyContinue"
$dir = if ($PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot "service.py"))) { $PSScriptRoot } else { Join-Path $HOME "live-bahasa-translate" }
Write-Host "This will delete:" -ForegroundColor Yellow
Write-Host "  - the folder $dir (including its models and tools)"
Write-Host "  - downloaded Whisper / NLLB / Opus-MT / Silero models in the Hugging Face cache"
Write-Host "  - Python packages used only by this project (faster-whisper, ctranslate2, silero-vad, PyAudioWPatch, ...)"
if (-not $Yes) { if ((Read-Host "Type YES to continue") -ne "YES") { Write-Host "Cancelled."; return } }

Set-Location $HOME
# stop only this project's service and its tunnel
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match "service\.py" -or $_.Name -eq "cloudflared.exe" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Start-Sleep -Seconds 1
Remove-Item -Recurse -Force $dir
foreach ($c in @("$HOME\.cache\huggingface\hub", "$env:USERPROFILE\.cache\huggingface\hub")) {
    Get-ChildItem $c -Directory | Where-Object { $_.Name -match "whisper|nllb|opus-mt-id-en|silero" } | Remove-Item -Recurse -Force
}
Get-ChildItem "$HOME\.cache\torch\hub" -Directory | Where-Object Name -match "silero" | Remove-Item -Recurse -Force
Remove-Item "$env:TEMP\lbt_*", "$env:TEMP\cf_tunnel.log" -Force
if (Get-Command python -ErrorAction SilentlyContinue) {
    python -m pip uninstall -y faster-whisper ctranslate2 silero-vad PyAudioWPatch sentencepiece jiwer sacrebleu nvidia-cublas-cu12 nvidia-cudnn-cu12 websockets 2>$null | Out-Null
}
Write-Host "`nEverything removed. Storage is free again." -ForegroundColor Green
