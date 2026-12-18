@echo off
setlocal EnableExtensions
chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
title VideoAI Studio

set "PY_CMD=python"
if exist "%~dp0.venv-kokoro\Scripts\python.exe" (
    set "PY_CMD=%~dp0.venv-kokoro\Scripts\python.exe"
) else if exist "%~dp0venv\Scripts\python.exe" (
    set "PY_CMD=%~dp0venv\Scripts\python.exe"
)

if /i "%~1"=="freefield" goto opt_freefield
if /i "%~1"=="test" goto opt_test
if /i "%~1"=="menu" goto menu
if /i "%~1"=="help" goto help
if /i "%~1"=="-h" goto help
if /i "%~1"=="--help" goto help

:launch_studio
cd /d "%~dp0"
cls
echo =======================================================================
echo               VIDEOAI STUDIO - 100%% FREE AI VIDEO FACTORY
echo =======================================================================
echo.
echo   * Voice:   Kokoro Offline Neural ^& Edge-TTS (80+ Languages)
echo   * Cloud:   Kaggle LTX-Video 0.9.7 ^& Google Colab Wan 2.1 (API v2)
echo   * Modes:   Text-to-Video, Cinema Studio, Storyboard, Talking Avatar
echo   * Audio:   Auto-Music Bed, SFX Sound Design ^& Sidechain Ducking
echo   * Face:    Face Swap / Identity Recast ^& Multi-Segment Stitching
echo   * Guide:   See CLOUD_GPU_SETUP.md to connect a free Cloud GPU
echo.
echo   Python:  %PY_CMD%
where ffmpeg >nul 2>nul
if errorlevel 1 (
    echo   [WARN]   ffmpeg not found on PATH - video compositing will fail!
)
echo =======================================================================
echo   Starting Studio at http://localhost:5000 ...
echo   (Press Ctrl+C in this window anytime to stop the server)
echo =======================================================================
echo.

if not exist "%~dp0server.py" (
    echo [ERROR] server.py not found in %~dp0
    pause
    exit /b 1
)

start "" cmd /c "timeout /t 2 /nobreak >nul && start http://localhost:5000"
"%PY_CMD%" server.py
set "EXIT_CODE=%ERRORLEVEL%"
if not "%EXIT_CODE%"=="0" (
    echo.
    echo [ERROR] VideoAI Studio stopped unexpectedly with exit code %EXIT_CODE%.
    pause
)
exit /b %EXIT_CODE%

:opt_test
cd /d "%~dp0"
echo =======================================================================
echo   Running VideoAI Studio Automated Tests (No Paid Credits Used)...
echo =======================================================================
echo.
echo [1/3] Phase 1 Pipeline Tests...
"%PY_CMD%" -m unittest tests/test_phase1_pipeline.py -v
if errorlevel 1 exit /b %ERRORLEVEL%
echo.
echo [2/3] Phase 2 Cloud GPU Infrastructure Tests...
"%PY_CMD%" -m unittest tests/test_phase2_cloud.py -v
if errorlevel 1 exit /b %ERRORLEVEL%
echo.
echo [3/3] Windows UTF-8 Encoding Regression Tests...
"%PY_CMD%" -m unittest tests/test_windows_utf8_encoding.py -v
exit /b %ERRORLEVEL%

:opt_freefield
cls
echo =======================================================================
echo   Launching Freefield Standalone Suite (120+ Open-Weights Apps)...
echo =======================================================================
cd /d "%~dp0freefield"
start "" cmd /c "timeout /t 2 /nobreak >nul && start http://127.0.0.1:3005"
node --env-file-if-exists=.env --experimental-strip-types --disable-warning=ExperimentalWarning server/server.ts
exit /b %ERRORLEVEL%

:menu
cd /d "%~dp0"
cls
echo =======================================================================
echo                    VIDEOAI STUDIO CONTROL PANEL
echo =======================================================================
echo.
echo   [1] Launch VideoAI Web Studio (Default - http://localhost:5000)
echo   [2] Launch Freefield Standalone Suite (120+ Apps - http://localhost:3005)
echo   [3] Test Local Kokoro TTS Voice Engine
echo   [4] Test Face Swap and Video Recast
echo   [5] Launch Remotion Studio (Canvas Animation Preview)
echo   [6] Run Automated Phase 1 ^& Phase 2 Test Suites
echo   [0] Exit
echo.
echo =======================================================================
set "choice=1"
set /p "choice=Enter choice [0-6] (Default: 1): "

if "%choice%"=="1" goto launch_studio
if "%choice%"=="2" goto opt_freefield
if "%choice%"=="3" (
    cd /d "%~dp0"
    "%PY_CMD%" test_kokoro.py
    pause
    goto menu
)
if "%choice%"=="4" (
    cd /d "%~dp0"
    if not exist "shorts\faceswap-results" mkdir "shorts\faceswap-results"
    "%PY_CMD%" tools\face_swap_engine.py --source media\projects\dancing-girl\b2-dance.png --target media\projects\dancing-girl\b1-dance.png --out shorts\faceswap-results\menu_test.jpg
    pause
    goto menu
)
if "%choice%"=="5" (
    cd /d "%~dp0remotion"
    call npm run studio
    pause
    goto menu
)
if "%choice%"=="6" (
    call :opt_test
    pause
    goto menu
)
if "%choice%"=="0" exit /b 0
goto menu

:help
echo Usage:
echo   run.bat            : Launch VideoAI Web Studio (http://localhost:5000)
echo   run.bat menu       : Open interactive tool selector
echo   run.bat test       : Run automated Phase 1 ^& Phase 2 verification tests
echo   run.bat freefield  : Launch standalone Freefield Suite (http://localhost:3005)
exit /b 0
