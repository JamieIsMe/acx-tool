@echo off
rem Builds ACX-Tool.exe locally into dist\ACX-Tool\ (same as the GitHub release build).
pip install -r requirements.txt pyinstaller || exit /b 1
pyinstaller --noconfirm --onefile --windowed --name ACX-Tool ^
  --collect-submodules modes ^
  --hidden-import pynput.keyboard._win32 --hidden-import pynput.mouse._win32 ^
  main.py || exit /b 1
if not exist dist\ACX-Tool mkdir dist\ACX-Tool
move /y dist\ACX-Tool.exe dist\ACX-Tool\ >nul
copy /y config.json dist\ACX-Tool\ >nul
copy /y README.md dist\ACX-Tool\ >nul
xcopy /e /i /y images dist\ACX-Tool\images >nul
xcopy /e /i /y routes dist\ACX-Tool\routes >nul
if exist profiles xcopy /e /i /y profiles dist\ACX-Tool\profiles >nul
echo.
echo Done: dist\ACX-Tool\ACX-Tool.exe
