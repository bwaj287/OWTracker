@echo off
cd /d "%~dp0"
set "OWTRACKER_OCR_PROVIDER=directml"
if exist "%~dp0.venv-ocr-dml-test\Scripts\pythonw.exe" (
    start "" "%~dp0.venv-ocr-dml-test\Scripts\pythonw.exe" app\owtracker_ui.py
    exit /b
)
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw app\owtracker_ui.py
) else (
    start "" python app\owtracker_ui.py
)
exit /b
