# 저장소 위치를 박아 두면 옮기는 순간 전부 죽는다. 2026-12-01 에 그랬다 —
# 저장소만 옮기고 이 줄이 남아 09:22 이후 수집기가 _common.ps1 을 못 찾아
# 즉사했는데, 작업 스케줄러에는 로그만 쌓였다. 제 위치에서 구한다.
$REPO = Split-Path $PSScriptRoot -Parent
$LOG_DIR = "$REPO\logs"
if (-not (Test-Path $LOG_DIR)) { New-Item -ItemType Directory -Path $LOG_DIR | Out-Null }
$transcript = "$LOG_DIR\run_daily_brief_$(Get-Date -Format 'yyyyMMdd_HHmmss').transcript"
Start-Transcript -Path $transcript -Append -Force | Out-Null
try {
    # 이 스크립트는 원래 .env 를 직접 파싱하고 python 만 실행했다. 로그도, 슬랙도,
    # 종료 코드도 없어서 실패하면 아무 흔적이 남지 않았다(logs\ 에 기록 자체가 없었다).
    # 파이썬 쪽이 load_dotenv() 를 하므로 수동 파싱은 필요 없다.
    . "$REPO\scripts\_common.ps1"
    # 브리핑은 DB 와 모델만 쓴다. 사이트를 안 건드리므로 자물쇠에서 뺀다.
    Invoke-Collector -module "collector.daily_brief_generator" -label "DailyBrief" -timeoutMin 4 -site ""
} catch {
    Write-Host "FATAL: $_"
    $global:OY_FAILED = [int]$global:OY_FAILED + 1
} finally {
    Stop-Transcript | Out-Null
}

# powershell -File 은 exit 를 안 쓰면 무조건 0 을 돌려준다.
if ([int]$global:OY_FAILED -gt 0) { exit 1 }
exit 0
