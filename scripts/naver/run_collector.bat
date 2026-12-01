@echo off
chcp 65001 > nul
cd /d "%~dp0..\.."

set PYTHONIOENCODING=utf-8
for /f "tokens=2 delims==" %%I in ('wmic os get localdatetime /value') do set DT=%%I
set LOG_FILE=logs\naver_collector_%DT:~0,8%.txt
if not exist logs mkdir logs

echo [%date% %time%] naver collector start >> %LOG_FILE%
"%CD%\venv\Scripts\python.exe" -u -m collector.naver_collector >> %LOG_FILE% 2>&1
set RC=%ERRORLEVEL%
echo [%date% %time%] naver collector done >> %LOG_FILE%

rem .bat 는 마지막 명령의 exit code 를 돌려준다. echo 로 끝나면 python 이
rem 죽어도 작업 스케줄러에 0x0(성공)으로 남는다.
exit /b %RC%
