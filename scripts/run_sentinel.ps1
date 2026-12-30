# 저장소 위치를 박아 두면 옮기는 순간 전부 죽는다. 2026-12-01 에 그랬다 —
# 저장소만 옮기고 이 줄이 남아 09:22 이후 수집기가 _common.ps1 을 못 찾아
# 즉사했는데, 작업 스케줄러에는 로그만 쌓였다. 제 위치에서 구한다.
$REPO = Split-Path $PSScriptRoot -Parent
$LOG_DIR = "$REPO\logs"
if (-not (Test-Path $LOG_DIR)) { New-Item -ItemType Directory -Path $LOG_DIR | Out-Null }
$transcript = "$LOG_DIR\run_sentinel_$(Get-Date -Format 'yyyyMMdd_HHmmss').transcript"
Start-Transcript -Path $transcript -Append -Force | Out-Null
$fatal = $false
try {
    . "$REPO\scripts\_common.ps1"
    # 전체 스윕 — 각 수집기에 붙은 단계별 점검이 놓치는 항목(자사 완전성, AI 생성물)까지 확인
    # 파수꾼은 DB 만 읽는다. 사이트를 안 건드리므로 자물쇠에서 뺀다.
    Invoke-Collector -module "collector.sentinel" -label "Sentinel" -timeoutMin 5 -site ""
} catch {
    Write-Host "FATAL: $_"
    $fatal = $true
} finally {
    Stop-Transcript | Out-Null
}

# powershell -File 은 exit 를 안 쓰면 무조건 0 을 돌려준다.
# 그래서 수집기가 죽어도 작업 스케줄러에는 0x0(성공)으로 남았다.
# 실패가 있으면 비0 으로 끝내야 스케줄러·외부 감시가 장애를 본다.
#
# 그런데 비0 이 전부 같은 뜻은 아니다. '점검이 걸렸다'(이미 슬랙에 보냈다) 와
# '파수꾼이 아예 못 돌았다' 를 같은 1 로 끝내면, 감시자가 죽은 날이 '늘 그렇듯
# 점검 몇 개 걸렸겠지' 로 읽히고 초록으로 지나간다. 자체 보고만 10 으로 끝낸다.
#
# 가르는 근거는 OY_FAILED(몇 건 실패했나)가 아니라 **파이썬이 돌려준 코드 그대로**
# 다. traceback 으로 죽어도 파이썬은 1 로 끝나는데, OY_FAILED 로만 보면 그것까지
# '실패 1건' 이라 자체 보고로 새어 나간다. 파수꾼이 제 발로 10 을 돌려줬을 때만
# 자체 보고로 친다 (collector/sentinel.py 의 SELF_REPORT_EXIT).
if ($fatal -or [int]$global:OY_TIMEOUT -gt 0) { exit 1 }
if ([int]$global:OY_LAST_CODE -eq $OY_SELF_REPORT_CODE) { exit $OY_SELF_REPORT_CODE }
if ([int]$global:OY_FAILED -gt 0) { exit 1 }
exit 0
