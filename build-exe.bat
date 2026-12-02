@echo off
REM Rebuild EmailBlaster.exe — double-click this file after every git pull.
REM Needs: Python 3.10+ with PyInstaller (python -m pip install pyinstaller)
cd /d "%~dp0"
python -m PyInstaller --clean --noconfirm --onefile --windowed --name EmailBlaster --collect-data tzdata main.py
echo.
echo Done: dist\EmailBlaster.exe
pause
