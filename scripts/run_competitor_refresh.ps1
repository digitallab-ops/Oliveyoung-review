# 토요일에 몰아 받던 것을 평일로 쪼갠다.
#
# 2026-12-12·19·26 (모두 토요일) 이 스크립트가 낮에 리뷰 5,386 / 6,434 /
# 7,381 건을 한 번에 받고 끝낸 뒤, 그날 16:00 과 17:10 의 자사 리뷰 수집이
# '첫 요청부터' 429 였다. 12/19·12/26 은 다음날 06:00 까지 막혀 있다가
# 07:10 에 풀렸다 — 그래서 12/20·12/27 06:00 도 같이 접혔다. 올리브영
# 리뷰 API 쿼터를 이 run 하나가 다 쓴 것이다. 받은 양이 늘수록 막힌 시간도
# 길어졌으니, 속도보다 '하루에 얼마나 받았나' 가 걸린 것으로 본다.
#
# 그래서 수집과 요약을 떼어 모드로 나눈다. 주간 총량(105분)은 그대로 두고
# 평일 다섯 번으로 쪼개면, 하루치 burst 가 1/5 로 준다. 백필 일정은 안 밀린다.
#   OY_CompetitorCollect  월~금 20:30  -Mode collect -Minutes 21   (5 x 21 = 105분)
#   OY_CompetitorRefresh  토    10:30  -Mode summarize             (요약만)
# 요약은 OpenAI 와 DB 만 쓴다. 올리브영을 안 건드리니 쪼갤 이유가 없고,
# 월요일 11:00 의 OY_CompetitorAnalysis 보다 앞서기만 하면 된다.
#
# both 는 예전 그대로다. 수동으로 한 번에 돌릴 때 쓴다.
param(
    [ValidateSet('collect', 'summarize', 'both')]
    [string]$Mode = 'both',
    # 수집에 쓸 분. 0 이면 모드별 기본값(both=105, collect=21).
    [int]$Minutes = 0
)

# 저장소 위치를 박아 두면 옮기는 순간 전부 죽는다. 2026-12-01 에 그랬다 —
# 저장소만 옮기고 이 줄이 남아 09:22 이후 수집기가 _common.ps1 을 못 찾아
# 즉사했는데, 작업 스케줄러에는 로그만 쌓였다. 제 위치에서 구한다.
$REPO = Split-Path $PSScriptRoot -Parent
$LOG_DIR = "$REPO\logs"
if (-not (Test-Path $LOG_DIR)) { New-Item -ItemType Directory -Path $LOG_DIR | Out-Null }
$transcript = "$LOG_DIR\run_competitor_refresh_${Mode}_$(Get-Date -Format 'yyyyMMdd_HHmmss').transcript"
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
    # lockWaitMin 을 따로 준다. 안 주면 자기 제한시간만큼 자물쇠를
    # 기다리는데, 그러면 기다리다 작업 한도를 다 써 버리고 정작 수집은
    # 한 줄도 못 한다. 못 잡으면 다음 차례에 돈다 — 평일로 쪼갠 뒤로는
    # 하루 걸러도 다음날 이어받으니 주간 손실이 1/5 로 줄었다.
    # --minutes 는 -timeoutMin 보다 작게 둔다. 자기가 먼저 멈추게 하려는
    # 것이다. taskkill 로 끊기면 마무리 요약이 안 남아 어디까지 했는지 모른다.
    if ($Mode -ne 'summarize') {
        if ($Minutes -le 0) { $Minutes = if ($Mode -eq 'collect') { 21 } else { 105 } }
        # 상품 하나에 약 2.6분이 든다. 제 시간에 멈춰도 마지막 상품을 끝내느라
        # 그만큼 넘길 수 있어, 안전망은 넉넉히 둔다.
        $timeout  = $Minutes + 9
        $lockWait = [Math]::Max(5, [int]($Minutes / 4))
        Invoke-Collector -module "collector.competitor_pipeline" -label "CompetitorPipeline" `
            -timeoutMin $timeout -lockWaitMin $lockWait -extraArgs "--minutes $Minutes"
    }

    # --limit 은 한 run 의 모델 호출 수를 묶는다. 경쟁사만 372개라 제한이 없으면
    # 한 번에 몇 백 번을 부른다. 40개씩이면 밀린 372개가 10주 안에 다 돌고,
    # 그 뒤로는 30일 지난 것만 조금씩 다시 만든다(summarizer 의 STALE_DAYS).
    # -site "" — 요약은 OpenAI 와 DB 만 쓴다. 올리브영을 안 건드리는데 자물쇠를
    # 40분이나 쥐고 있으면 뒤에 오는 수집기만 굶는다.
    if ($Mode -ne 'collect') {
        Invoke-Collector -module "collector.summarizer" -label "CompetitorSummarizer" `
            -timeoutMin 40 -extraArgs "--mode competitors --limit 40" -site ""
    }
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
