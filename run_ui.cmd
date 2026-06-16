@echo off
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw app\owtracker_ui.py
) else (
    start "" python app\owtracker_ui.py
)
exit /b
