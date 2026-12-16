@echo off
setlocal
cd /d "%~dp0" || exit /b 1
pixi run --quiet --locked --environment afwateringseenheden run-maken
if errorlevel 1 pause
