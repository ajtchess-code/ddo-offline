@echo off
rem Record a DDO session, decode it, scrub personal data and upload it for review.
cd /d "%~dp0.."
if exist "runtime\python.exe" (
    "runtime\python.exe" -m ddo_offline capture %*
) else (
    python -m ddo_offline capture %*
)
pause
