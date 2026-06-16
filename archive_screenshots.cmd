@echo off
cd /d "%~dp0"
python -X utf8 app\screenshot_archive.py --keep-days 7
pause
