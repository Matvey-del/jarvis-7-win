@echo off
chcp 65001 >nul
cd /d "%~dp0"
python -m pip install pyinstaller==5.13.2
pyinstaller --noconfirm --clean --windowed --name JARVIS main.py
echo EXE находится в папке dist\JARVIS
pause
