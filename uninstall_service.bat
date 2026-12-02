@echo off
REM Removes the LabGateway service. Run as administrator.
cd /d "%~dp0"
nssm.exe stop LabGateway
nssm.exe remove LabGateway confirm
netsh advfirewall firewall delete rule name="LabGateway"
pause
