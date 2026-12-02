@echo off
rem Saves all changes and pushes them to GitHub (run after publish.bat has been done once).
cd /d "%~dp0"
set "PATH=%PATH%;C:\Program Files\GitHub CLI"
git add -A
git commit -m "%*" 2>nul || git commit -m "Update"
git push -u origin main
echo.
echo Pushed. GitHub Pages updates in 1-2 minutes.
pause
