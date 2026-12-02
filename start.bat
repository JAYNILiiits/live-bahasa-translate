@echo off
rem Double-click to start. Options: start.bat -Viewers "Vidya,Rahul" -Model turbo -CartUrl "<link>" -LocalOnly
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start.ps1" %*
