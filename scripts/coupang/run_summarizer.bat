@echo off
chcp 65001 > nul
cd /d "c:\oliveyounginsight\Ollive0-CellFusionC-Review"

set PYTHONIOENCODING=utf-8
for /f "tokens=2 delims==" %%I in ('wmic os get localdatetime /value') do set DT=%%I
set LOG_FILE=logs\coupang_summarizer_%DT:~0,8%.txt
if not exist logs mkdir logs

echo [%date% %time%] coupang summarizer start >> %LOG_FILE%
"c:\oliveyounginsight\Ollive0-CellFusionC-Review\venv\Scripts\python.exe" -u -m collector.coupang_summarizer >> %LOG_FILE% 2>&1
set RC=%ERRORLEVEL%
echo [%date% %time%] coupang summarizer done (exit=%RC%) >> %LOG_FILE%

rem A .bat returns the exit code of its LAST command. Ending on "echo"
rem always returns 0, so python failures looked like success in Task
rem Scheduler. collector/coupang_rank.py raises sys.exit(7) when it
rem collects nothing (bot-blocked) - that 7 was swallowed here until
rem 2026-11-23. See docs/migration_checklist.md.
exit /b %RC%
