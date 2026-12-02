@echo off
cd /d "%~dp0.."
if exist "runtime\python.exe" (
    "runtime\python.exe" -m ddo_offline update
) else (
    python -m ddo_offline update
)
pause
