@echo off
chcp 65001 > nul
cd /d "%~dp0..\.."

set PYTHONIOENCODING=utf-8
set LOG_FILE=logs\collector_%date:~0,4%%date:~5,2%%date:~8,2%.txt
if not exist logs mkdir logs

echo [%date% %time%] ?? ?? >> %LOG_FILE%
"C:\Program Files\Python312\python.exe" -u -m collector.pipeline >> %LOG_FILE% 2>&1
set RC=%ERRORLEVEL%
"C:\Program Files\Python312\python.exe" -u -m collector.rank_collector >> %LOG_FILE% 2>&1
echo [%date% %time%] ?? ?? >> %LOG_FILE%

rem .bat 는 마지막 명령의 exit code 를 돌려준다. echo 로 끝나면 python 이
rem 죽어도 작업 스케줄러에 0x0(성공)으로 남는다.
exit /b %RC%
