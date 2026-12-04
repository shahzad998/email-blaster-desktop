@echo off
REM Build EmailBlaster.exe with Nuitka (a real compiler, not a packer).
REM Needs on Windows: Python 3.11 + a C compiler. Either:
REM   - Visual Studio Build Tools, C++ workload (recommended), or
REM   - add --mingw64 to the command below (Nuitka downloads MinGW64).
REM First time only:  pip install nuitka
REM First build takes several minutes. Later builds are faster.

python -m nuitka --mode=onefile --windows-disable-console ^
  --enable-plugin=tk-inter --include-package-data=tzdata ^
  --assume-yes-for-downloads ^
  --output-filename=EmailBlaster --output-dir=dist-nuitka main.py

echo.
echo Done. The exe is at dist-nuitka\EmailBlaster.exe
pause
