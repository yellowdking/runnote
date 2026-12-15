@echo off
setlocal
cd /d "%~dp0"
if exist "%~dp0dist\RunNote\RunNote.exe" (
    start "" "%~dp0dist\RunNote\RunNote.exe"
) else if exist "%~dp0dist\RunNote.exe" (
    start "" "%~dp0dist\RunNote.exe"
) else (
    pythonw -m runnote.app 2>nul || python -m runnote.app
)
endlocal
