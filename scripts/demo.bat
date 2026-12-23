@echo off
rem ===========================================================================================
rem  AP Coder for a demo or a rehearsal: the same AP Coder as APProcessor.bat, with a data folder
rem  of its own (APCoder-demo in your user folder), so a demo never mixes with your own invoices,
rem  approvals and settings, and the sample invoices can be imported again however often.
rem
rem  Double-click it here, in the scripts folder. Close the usual AP Coder window first (one AP Coder
rem  runs at a time). A new folder opens ready to give: sample GL accounts, no sign-in, no LM Studio.
rem  "Start the demo again", at the foot of the menu, puts it back to its beginning; your own data
rem  folder is never touched. On a Mac or Linux: scripts/demo.command. Run sheet: docs\DEMO_RUN_SHEET.md.
rem ===========================================================================================
setlocal
rem  Opened inside the ZIP (Windows unpacks only this file) or copied out of its folder: said, not a window that
rem  closes at once (B-4320).
if not exist "%~dp0..\APProcessor.bat" goto :notunzipped
set "AP_PRIVATE_DIR=%USERPROFILE%\APCoder-demo"
rem  scripts\my_invoices.bat: the same, in another folder, to try invoices of your own.
if "%AP_MY_INVOICES%"=="1" set "AP_PRIVATE_DIR=%USERPROFILE%\APCoder-my-invoices"
if "%AP_MY_INVOICES%"=="1" (echo AP Coder, on invoices of your own. One moment...) else (echo AP Coder demo, on made-up invoices. One moment...)
rem  A demo: it never cleans up your own AP Coder folder or moves its desktop shortcut (B-1510).
set "AP_DEMO=1"
rem  The per-user settings (the reviewer name, the installs) as a copy for the demo, kept beside the real
rem  file: a name saved in Settings during the demo never renames your own AP Coder (B-1505).
if not exist "%USERPROFILE%\.ap_coder\demo_settings.json" if exist "%USERPROFILE%\.ap_coder\settings.json" copy /y "%USERPROFILE%\.ap_coder\settings.json" "%USERPROFILE%\.ap_coder\demo_settings.json" >nul
set "AP_USER_SETTINGS=%USERPROFILE%\.ap_coder\demo_settings.json"
rem  Whose name the approvals carry, when none was ever saved in Settings on this computer.
if not defined AP_REVIEWER set "AP_REVIEWER=Demo reviewer"
call "%~dp0..\APProcessor.bat" %*
exit /b %errorlevel%

:notunzipped
echo.
echo The demo can't find AP Coder's files: the ZIP was opened without unzipping it, or demo.bat was copied out of
echo its folder.
echo What to do: right-click the ZIP, choose Extract All, open the extracted folder, then its scripts folder, and
echo double-click demo.bat there.
if not defined AP_NO_PAUSE pause
exit /b 1
