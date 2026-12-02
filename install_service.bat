@echo off
REM ======================================================================
REM  Installs lab_gateway.py as a Windows service "LabGateway":
REM    - starts automatically when Windows boots (no login needed)
REM    - restarts automatically if it crashes
REM  Requirements: nssm.exe in this folder (https://nssm.cc/download, win64\nssm.exe)
REM  Run this file with right-click -> "Run as administrator".
REM ======================================================================
setlocal
cd /d "%~dp0"
REM Folder without trailing backslash: "C:\LabGateway\" would be read as C:\LabGateway" by nssm
set "DIR=%~dp0"
set "DIR=%DIR:~0,-1%"
set SVC=LabGateway
set "NSSM=%DIR%\nssm.exe"

if not exist "%NSSM%" (
  echo nssm.exe not found in %DIR%
  echo Download it from https://nssm.cc/download and copy win64\nssm.exe here.
  pause & exit /b 1
)

REM Real path of python.exe (not the Microsoft Store alias)
for /f "delims=" %%i in ('python -c "import sys; print(sys.executable)"') do set "PY=%%i"
if not defined PY (
  echo Python not found. Install Python and tick "Add to PATH".
  pause & exit /b 1
)
echo Using Python: %PY%

REM Python packages the service needs
"%PY%" -m pip install --quiet -r "%DIR%\requirements.txt"

if not exist "%DIR%\logs" mkdir "%DIR%\logs"

"%NSSM%" stop %SVC% >nul 2>&1
"%NSSM%" remove %SVC% confirm >nul 2>&1

"%NSSM%" install %SVC% "%PY%" "%DIR%\lab_gateway.py"
"%NSSM%" set %SVC% AppDirectory "%DIR%"
"%NSSM%" set %SVC% DisplayName "Lab Gateway (analyzers to ERPNext)"
"%NSSM%" set %SVC% Description "Receives lab analyzer results and sends them to ERPNext"
"%NSSM%" set %SVC% Start SERVICE_AUTO_START
"%NSSM%" set %SVC% AppExit Default Restart
"%NSSM%" set %SVC% AppRestartDelay 5000
"%NSSM%" set %SVC% AppStdout "%DIR%\logs\service_console.log"
"%NSSM%" set %SVC% AppStderr "%DIR%\logs\service_console.log"
"%NSSM%" set %SVC% AppRotateFiles 1
"%NSSM%" set %SVC% AppRotateBytes 10485760

REM Allow analyzers to connect (port 9998 = AU480; add more ports here later)
netsh advfirewall firewall delete rule name="LabGateway" >nul 2>&1
netsh advfirewall firewall add rule name="LabGateway" dir=in action=allow protocol=TCP localport=9998

"%NSSM%" start %SVC%
timeout /t 5 /nobreak >nul
"%NSSM%" status %SVC%
echo.
echo Done. Logs: %DIR%\logs\gateway.log
pause
