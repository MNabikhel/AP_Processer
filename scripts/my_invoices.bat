@echo off
rem  AP Coder to try some invoices of your own: the demo (demo.bat), in a folder of its own, APCoder-my-invoices in
rem  your user folder. Your usual AP Coder and the demo never see them. Close any AP Coder window first. To erase it
rem  all: close AP Coder and delete that folder. Step by step: docs\PILOT.md, "Try ten of your own invoices".
setlocal
set "AP_MY_INVOICES=1"
call "%~dp0demo.bat" %*
exit /b %errorlevel%
