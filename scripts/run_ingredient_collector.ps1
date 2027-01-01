# 저장소 위치를 박아 두면 옮기는 순간 전부 죽는다. 2026-12-01 에 그랬다 —
# 저장소만 옮기고 이 줄이 남아 09:22 이후 수집기가 _common.ps1 을 못 찾아
# 즉사했는데, 작업 스케줄러에는 로그만 쌓였다. 제 위치에서 구한다.
$REPO = Split-Path $PSScriptRoot -Parent
$LOG_DIR = "$REPO\logs"
if (-not (Test-Path $LOG_DIR)) { New-Item -ItemType Directory -Path $LOG_DIR | Out-Null }
$transcript = "$LOG_DIR\run_ingredient_collector_$(Get-Date -Format 'yyyyMMdd_HHmmss').transcript"
Start-Transcript -Path $transcript -Append -Force | Out-Null
try {
    . "$REPO\scripts\_common.ps1"

    # 이 수집기는 그동안 작업 스케줄러에 아예 없었다. 파수꾼의 '자사 전성분 장기 미수집'
    # 은 울리는데 그걸 해소할 자동 실행이 없어서, 사람이 생각날 때만 돌았다.
    #
    # 대상을 안 끊으면 미수집 전부(경쟁사 포함 수백 개)를 한 번에 돌아 끝을
    # 예측할 수 없다. 상품당 1.5~3초다. 그래서 --limit 으로 한 번에 처리할
    # 양을 묶는다. 전성분은 자주 바뀌지 않으니 하루 120개면 밀리지 않는다.
    #
    # 자사가 먼저 처리된다(ORDER BY is_competitor). 비교의 기준값이라서다.
    Invoke-Collector -module "collector.ingredient_collector" -label "IngredientCollector" `
        -timeoutMin 20 -extraArgs "--limit 120" -sentinelStage "ours"
} catch {
    Write-Host "FATAL: $_"
    $global:OY_FAILED = [int]$global:OY_FAILED + 1
} finally {
    Stop-Transcript | Out-Null
}

# powershell -File 은 exit 를 안 쓰면 무조건 0 을 돌려준다.
# 그래서 수집기가 죽어도 작업 스케줄러에는 0x0(성공)으로 남았다.
if ([int]$global:OY_FAILED -gt 0) { exit 1 }
exit 0
