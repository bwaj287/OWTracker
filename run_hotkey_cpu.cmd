@echo off
cd /d "%~dp0"
set "OWTRACKER_OCR_PROVIDER="
set "OWTRACKER_OCR_CUDA="
set "OWTRACKER_OCR_DIRECTML="
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw app\owtracker_ui.py
) else (
    start "" python app\owtracker_ui.py
)
exit /b
