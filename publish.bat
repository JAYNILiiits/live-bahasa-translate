@echo off
rem One-time: publishes this folder as a PUBLIC GitHub repo and turns on GitHub Pages.
cd /d "%~dp0"
set "PATH=%PATH%;C:\Program Files\GitHub CLI"
where gh >nul 2>&1 || (echo Installing GitHub CLI... & winget install --id GitHub.cli -e --accept-source-agreements --accept-package-agreements & echo. & echo Close this window and run publish.bat again. & pause & exit /b)
gh auth status >nul 2>&1 || gh auth login -w -h github.com -p https
if not exist .git git init -b main
git add -A
git commit -m "Live Bahasa captions" 2>nul
gh repo create live-bahasa-translate --public --source . --push || (echo Repo may already exist; pushing... & git push -u origin main)
for /f %%u in ('gh api user --jq .login') do set U=%%u
gh api -X POST repos/%U%/live-bahasa-translate/pages -f "source[branch]=main" -f "source[path]=/" >nul 2>&1
echo.
echo DONE. Share this link (live in ~1-2 min):
echo https://%U%.github.io/live-bahasa-translate/
pause
