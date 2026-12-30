# 저장소 위치를 박아 두면 옮기는 순간 전부 죽는다. 2026-12-01 에 그랬다 —
# 저장소만 옮기고 이 줄이 남아 09:22 이후 수집기가 _common.ps1 을 못 찾아
# 즉사했는데, 작업 스케줄러에는 로그만 쌓였다. 제 위치에서 구한다.
$REPO = Split-Path $PSScriptRoot -Parent
$LOG_DIR = "$REPO\logs"
if (-not (Test-Path $LOG_DIR)) { New-Item -ItemType Directory -Path $LOG_DIR | Out-Null }
$transcript = "$LOG_DIR\run_review_collector_$(Get-Date -Format 'yyyyMMdd_HHmmss').transcript"
Start-Transcript -Path $transcript -Append -Force | Out-Null
try {
    . "$REPO\scripts\_common.ps1"

    # 이 스크립트를 작업 두 개가 똑같이 실행한다.
    #     OY_ReviewCollector  06:00, 16:00
    #     OY_Review_Retry     07:10, 17:10
    # OY_Review_Retry 는 이름만 재시도였다 — 앞 run 이 성공했든 말든 무조건 돌아서
    # 같은 상품 46개를 70분 만에 다시 긁었고, 올리브영이 429 로 막으면 그 run 은
    # 36분을 백오프로 태우다 강제 종료됐다(실측: 로그 31일 중 22일).
    # 정작 건지는 양은 DB 기준 3~5건이다(2026-11-24 07시 3건 / 17시 5건,
    # 11-25 07시 4건 / 17시 2건 — 같은 날 첫 run 은 각각 80·43건).
    # 그래서 '최근 3시간 안에 성공한 적이 있으면' Pipeline 을 건너뛴다.
    # 06:00 과 16:00 은 10시간 떨어져 있어 서로를 막지 않는다.
    # 앞 run 이 실패했으면 성공 기록이 없으므로 재시도는 그대로 돈다 — 진짜 재시도.
    $pipeLog     = "$LOG_DIR\collector_pipeline_$(Get-Date -Format 'yyyyMMdd').log"
    $skipPipeline = $false
    if (Test-Path $pipeLog) {
        $lastOk = Get-Content $pipeLog -Encoding UTF8 |
                  Where-Object { $_ -match '^\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\] OK\s*$' } |
                  Select-Object -Last 1
        if ($lastOk -and $lastOk -match '^\[(.+?)\] OK\s*$') {
            # [ref] 로 넘길 변수는 타입이 박혀 있어야 한다. $null 인 채로 넘기면
            # PS 5.1 이 TryParseExact 오버로드를 못 찾고 MethodCountCouldNotFindBest 로 죽는다.
            [datetime]$okTime = [datetime]::MinValue
            if ([datetime]::TryParseExact($matches[1], 'yyyy-MM-dd HH:mm:ss',
                    [Globalization.CultureInfo]::InvariantCulture,
                    [Globalization.DateTimeStyles]::None, [ref]$okTime)) {
                $ageMin = [int]((Get-Date) - $okTime).TotalMinutes
                if ($ageMin -ge 0 -and $ageMin -lt 180) {
                    $skipPipeline = $true
                    Write-Host "[SKIP] Pipeline — ${ageMin}분 전($($matches[1]))에 이미 성공했다."
                }
            }
        }
    }

    # timeoutMin 은 원래 받기만 하고 쓰이지 않아서, 40분 걸려도 그냥 돌았다.
    # 실제로 적용되게 고친 뒤 30분이 정상 실행(23~36분)을 자르기 시작했다.
    # 평소보다 확실히 오래 걸릴 때만 끊기도록 여유를 둔다.
    # 작업 자체의 제한은 45분(OY_ReviewCollector)이라 그 안에 들어가야 한다 —
    # 뒤의 순위 수집까지 포함해 36+5 = 41분.
    if (-not $skipPipeline) {
        Invoke-Collector -module "collector.pipeline"   -label "Pipeline"      -timeoutMin 36 -sentinelStage "review"
    }
    # 순위 수집은 가볍고 자주 돌수록 좋아서 건너뛰지 않는다.
    # 제한이 5분이었는데 실측이 3분 30초라 여유가 90초뿐이었고, 매시 :10 의
    # OY_RankCollector 와 겹치면 서로 느려져 12-02 07:10, 12-10 16:00 에 터졌다.
    # 겹치는 건 _common.ps1 의 모듈 자물쇠가 막는다. 여기서는 여유만 넓힌다.
    # 이 작업(OY_ReviewCollector)의 한도가 45분이라 36+8=44 까지만 쓸 수 있다.
    Invoke-Collector -module "collector.rank_collector" -label "RankCollector" -timeoutMin 8  -sentinelStage "rank"
} catch {
    Write-Host "FATAL: $_"
    $global:OY_FAILED = [int]$global:OY_FAILED + 1
} finally {
    Stop-Transcript | Out-Null
}

# powershell -File 은 exit 를 안 쓰면 무조건 0 을 돌려준다.
# 그래서 수집기가 죽어도 작업 스케줄러에는 0x0(성공)으로 남았다.
# 실패가 있으면 비0 으로 끝내야 스케줄러·외부 감시가 장애를 본다.
if ([int]$global:OY_FAILED -gt 0) { exit 1 }
exit 0
