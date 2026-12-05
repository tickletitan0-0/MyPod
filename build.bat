@echo off
setlocal
cd /d "%~dp0"
title MyPod build

set APP=MyPod
set ENTRY=quiet_player.py

echo.
echo ===== %APP% : build =====
echo.

where python >nul 2>&1
if errorlevel 1 (
    echo Python was not found on PATH. Install Python 3.10+ and tick "Add to PATH".
    goto :fail
)
if not exist "%ENTRY%" (
    echo %ENTRY% was not found next to build.bat.
    goto :fail
)

rem --- a private build environment keeps the exe small and the build repeatable
if not exist ".venv-build\Scripts\python.exe" (
    echo [1/4] Creating build environment...
    python -m venv .venv-build
    if errorlevel 1 goto :fail
)
call ".venv-build\Scripts\activate.bat"

echo [2/4] Installing requirements (this also refreshes yt-dlp)...
python -m pip install --upgrade pip --quiet
python -m pip install --upgrade -r requirements.txt pyinstaller --quiet
if errorlevel 1 goto :fail

set ICON_ARGS=
set DATA_ARGS=
if exist music.ico (
    set ICON_ARGS=--icon music.ico
    set DATA_ARGS=--add-data "music.ico;."
) else (
    echo WARNING: music.ico not found - building without the icon.
)
if exist ChicagoFLF.ttf (
    set DATA_ARGS=%DATA_ARGS% --add-data "ChicagoFLF.ttf;."
) else (
    echo WARNING: ChicagoFLF.ttf not found - the app will use the system font.
)

echo [3/4] Building %APP%.exe with PyInstaller...
pyinstaller --noconfirm --clean --windowed --name %APP% %ICON_ARGS% %DATA_ARGS% --collect-all yt_dlp --collect-all yt_dlp_ejs --hidden-import mutagen %ENTRY%
if errorlevel 1 goto :fail
if not exist "dist\%APP%\%APP%.exe" (
    echo The build finished but dist\%APP%\%APP%.exe is missing.
    goto :fail
)
echo     OK: dist\%APP%\%APP%.exe

echo [4/4] Building the installer...
set "ISCC="
if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if exist "%LocalAppData%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LocalAppData%\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC goto :noinno
"%ISCC%" "%APP%.iss"
if errorlevel 1 goto :fail
echo.
echo Done. Installer is in the installer_output folder.
goto :end

:noinno
echo Inno Setup 6 was not found, so the installer was skipped.
echo Install it from https://jrsoftware.org/isinfo.php and run build.bat again,
echo or open MyPod.iss in Inno Setup and press Compile.
goto :end

:fail
echo.
echo BUILD FAILED. Read the messages above.
endlocal
pause
exit /b 1

:end
endlocal
pause
