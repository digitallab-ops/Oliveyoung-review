# 저장소 위치를 박아 두면 옮기는 순간 전부 죽는다. 2026-12-01 에 그랬다 —
# 저장소만 옮기고 이 줄이 남아 09:22 이후 수집기가 _common.ps1 을 못 찾아
# 즉사했는데, 작업 스케줄러에는 로그만 쌓였다. 제 위치에서 구한다.
$REPO = Split-Path $PSScriptRoot -Parent
$LOG_DIR = "$REPO\logs"
if (-not (Test-Path $LOG_DIR)) { New-Item -ItemType Directory -Path $LOG_DIR | Out-Null }
$transcript = "$LOG_DIR\run_competitor_refresh_$(Get-Date -Format 'yyyyMMdd_HHmmss').transcript"
Start-Transcript -Path $transcript -Append -Force | Out-Null
try {
    . "$REPO\scripts\_common.ps1"

    # 경쟁사 쪽은 그동안 작업 스케줄러에 리뷰 수집도 요약도 없었다.
    # OY_CompetitorAnalysis(주간)만 있었는데, 그건 competitor_insights 를 만드는
    # 마지막 단계라 앞의 둘이 안 돌면 낡은 입력으로 돌 뿐이다.
    # 2026-12-04 기준 product_summaries 418건이 전부 2026-07-06 에 멈춰 있었고,
    # 대시보드 경쟁사 탭이 5개월 묵은 내용을 보여주고 있었다.
    #
    # 순서가 중요하다. 리뷰를 먼저 모으고, 그 리뷰로 요약을 만든다.
    # 작업 두 개로 나누면 순서를 보장할 수 없어 한 스크립트에 둔다.
    # 월요일 08:00 의 OY_CompetitorAnalysis 가 이 결과를 읽는다.
    # 60분으로는 못 끝낸다. 2026-12-05 와 12-10 두 번 다 꽉 채우고 잘렸다.
    # 경쟁사 상품이 2,348개인데 모듈에 중단점이 없어 매번 목록 처음부터 훑고,
    # 상품 사이 sleep(2.0~3.5초)만 합쳐도 한 시간을 넘긴다. 120분으로 올린다.
    #
    # lockWaitMin 을 따로 준다. 안 주면 자기 제한시간(120분)만큼 자물쇠를
    # 기다리는데, 그러면 기다리다 작업 한도를 다 써 버리고 정작 수집은
    # 한 줄도 못 한다. 20분 안에 못 잡으면 다음 주에 돈다.
    # --minutes 105 / -timeoutMin 120. 자기가 먼저 멈추게 둔다. taskkill 로
    # 끊기면 마무리 요약이 안 남아 어디까지 했는지 모른다. 120분은 안전망이다.
    Invoke-Collector -module "collector.competitor_pipeline" -label "CompetitorPipeline" `
        -timeoutMin 120 -lockWaitMin 20 -extraArgs "--minutes 105"

    # --limit 은 한 run 의 모델 호출 수를 묶는다. 경쟁사만 372개라 제한이 없으면
    # 한 번에 몇 백 번을 부른다. 40개씩이면 밀린 372개가 10주 안에 다 돌고,
    # 그 뒤로는 30일 지난 것만 조금씩 다시 만든다(summarizer 의 STALE_DAYS).
    # -site "" — 요약은 OpenAI 와 DB 만 쓴다. 올리브영을 안 건드리는데 자물쇠를
    # 40분이나 쥐고 있으면 뒤에 오는 수집기만 굶는다.
    Invoke-Collector -module "collector.summarizer" -label "CompetitorSummarizer" `
        -timeoutMin 40 -extraArgs "--mode competitors --limit 40" -site ""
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
