@echo off
REM Removes the LabGateway service. Run as administrator.
cd /d "%~dp0"
"%~dp0nssm.exe" stop LabGateway
"%~dp0nssm.exe" remove LabGateway confirm
netsh advfirewall firewall delete rule name="LabGateway"
pause
