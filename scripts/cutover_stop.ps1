<#
2026-12-19(토) 컷오버 — 1단계: 멈추기.

위시켓이 지정한 순서의 ①~③ 을 한다.
  ① 작업 스케줄러 정지  ② Slack 봇 정지  ③ 재검증 엔드포인트 차단
④(덤프 시작)는 위시켓이 한다 — 우리가 이관 슬랙방에 "①~③ 완료"를 남겨야 시작한다.

왜 스크립트인가:
  멈출 작업이 26개다. 손으로 끄면 반드시 빠뜨리고, 빠뜨린 하나가 덤프 도중에
  DB 에 쓰면 행 수 대사가 틀어진다. 되돌릴 때 '원래 켜져 있던 게 뭐였는지'도
  기억에 맡길 수 없어서 끄기 전 상태를 파일로 남긴다.

데이터 구멍:
  순위는 시계열이라 18~23시를 쉬면 그 6시간은 영영 못 되찾는다.
  그래서 멈추는 동안 collector.spool 이 DB 없이 받아 파일로 쌓는다.
  cutover_resume.ps1 이 flush 로 밀어 넣는다.

    .\cutover_stop.ps1 -WhatIf   # 리허설 — 대상만 보여준다
    .\cutover_stop.ps1           # 실제 실행
    .\cutover_stop.ps1 -Force    # 작업 이름이 안 맞아도 강행 (아래 참고)

⚠️ -WhatIf 는 '대상 목록' 까지만 확인한다.
   실제 정지·정지 확인·프로세스 점검은 전부 ShouldProcess 블록 안이라
   -WhatIf 로는 그 줄들이 한 번도 실행되지 않는다. 즉 -WhatIf 가 깨끗하다고
   '정지가 된다' 는 증명이 아니다. 그건 진짜로 돌려 봐야만 안다.

-Force 는 왜 있나:
  `$TASKS 에 적힌 이름이 스케줄러에 없으면 기본적으로 멈춘다(exit 1).
  이름이 바뀐 걸 모르고 지나가면 그 수집기는 안 꺼진 채 덤프가 돌고,
  그 데이터는 새 DB 에 없다. 이름이 바뀐 걸 이미 아는 경우에만 -Force 로 넘긴다.

재실행:
  안 꺼진 게 있어서 다시 돌릴 때, 이미 있는 상태 파일을 덮어쓰지 않는다.
  덮어쓰면 '원래 켜져 있었다' 가 'Disabled' 로 기록돼서 cutover_resume.ps1 이
  그걸 안 켠다. 처음부터 다시 받고 싶으면 상태 파일을 직접 지워라.
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    # 작업 이름이 `$TASKS 와 안 맞아도 강행한다. 이름이 바뀐 걸 아는 경우에만.
    [switch]$Force
)

# 저장소 위치를 박아 두면 옮기는 순간 전부 죽는다. 2026-12-01 에 그랬다 —
# 저장소만 옮기고 이 줄이 남아 09:22 이후 수집기가 _common.ps1 을 못 찾아
# 즉사했는데, 작업 스케줄러에는 로그만 쌓였다. 제 위치에서 구한다.
$REPO = Split-Path $PSScriptRoot -Parent
. "$REPO\scripts\_common.ps1"

$STATE = "$LOG_DIR\cutover_state.json"

# 지금 26개. 작업이 늘거나 줄면 여기와 위의 '멈출 작업이 N개' 를 같이 고친다.
# 세어 보지 않고 쓴 숫자는 금방 어긋난다 — 처음 적힌 '24개' 는 그때도 목록이
# 23개였고, 뒤에 OY_IngredientCollector·OY_CompetitorRefresh 가 붙어 25개가
# 되도록 그대로 남아 있었다. 2026-12-29 에 OY_CompetitorCollect 가 늘었다.
# 목록에서 빠진 건 아래 $strays 대조가 잡아 준다. 이 숫자는 사람이 읽는 용도다.
#
# ⚠️ 이름이 OY_ 로 시작하지 않는 것도 우리 것이다.
#    CP_*(쿠팡 8개)·Naver_*(2개) 는 작업 이름만 다를 뿐
#    이 저장소(C:\loki_project\oliveyounginsight\Ollive0-CellFusionC-Review)에서
#    collector.* 를 돌린다
#    = 우리 .env 를 읽는다 = 12/19 에 옮기는 바로 그 DB 에 쓴다.
#    빠뜨리면 덤프 도중에 버려질 옛 DB 로 들어가고, 그 데이터는 새 DB 에 없다.
#    특히 CP_Rank_1800 / CP_Summarizer_PM 은 18:00, Naver_Collector_PM 은 21:00 —
#    셋 다 컷오버 창(18:00~23:30) 안이다.
#
#    반대로 loki_project\cmslab_rival 쪽 CmsLab_* / CMSLab_* 는 남의 DB 다.
#    그쪽은 그쪽 tools\cutover_stop.ps1 이 처리한다 — 여기 넣지 마라.
$TASKS = @(
  # ── 올리브영 13개
  "OY_CompetitorAnalysis", "OY_DailyBrief",   "OY_DetailBiweekly", "OY_EventDetector",
  "OY_MCPWarm",            "OY_PriceCollector","OY_PromoCollector", "OY_Promo_Retry",
  "OY_RankCollector",      "OY_ReviewCollector","OY_Review_Retry",  "OY_Sentinel",
  "OY_SlackBot",
  # ── 쿠팡 8개 — collector.coupang_pipeline / _rank / _summarizer
  "CP_Pipeline_AM",   "CP_Pipeline_PM",
  "CP_Rank_0000",     "CP_Rank_0600",  "CP_Rank_1200", "CP_Rank_1800",
  "CP_Summarizer_AM", "CP_Summarizer_PM",
  # ── 네이버 2개 — collector.naver_collector
  "Naver_Collector_AM", "Naver_Collector_PM",
  # ── 전성분 1개 — collector.ingredient_collector
  "OY_IngredientCollector",
  # ── 경쟁사 2개
  #    Refresh(토) 는 summarizer(--mode competitors) 만 돌린다. 올리브영은
  #    안 건드리지만 DB 에 쓰므로 컷오버엔 멈춰야 한다.
  #    Collect(평일 20:30) 가 competitor_pipeline 을 맡는다 — 2026-12-29 에
  #    토요일 한 번을 평일 다섯 번으로 쪼개면서 생겼다.
  "OY_CompetitorRefresh", "OY_CompetitorCollect"
)

# 우리 작업이지만 DB 를 건드리지 않아 멈출 이유가 없는 것들.
# 아래 대조에서 '목록에 없는 작업' 으로 울리지 않게 여기에 적는다.
# OY_MigrationReminder 는 슬랙으로 일정만 알린다 — 오히려 컷오버 날 돌아야 한다.
# OY_TaskGuard 는 작업 스케줄러만 읽고 고친다. DB 를 안 건드리므로 멈출 이유가 없다.
$NO_DB_TASKS = @("OY_MigrationReminder", "OY_TaskGuard")

# 있으면 멈추고, 없어도 울리지 않는 작업.
#
# 왜 따로 두나: OY_TrafficLight 는 손으로 등록하는 것이라 기계마다 있을 수도
# 없을 수도 있다. $TASKS 에 넣으면 등록 전에 '스케줄러에 없는 작업' 으로 걸려
# 컷오버가 exit 1 로 멈추고, 아무 데도 안 적으면 등록 후에 '목록에 없는 우리
# 작업' 으로 걸려 또 멈춘다. 둘 다 통과해야 한다.
#
# 멈추기는 해야 한다 — 파수꾼을 돌려 DB 를 읽으므로, 컷오버 중에 돌면
# 옮기는 중인 옛 DB 에 붙어 '전부 빨강' 을 슬랙에 쏜다. 읽기만 하니 덤프를
# 망치지는 않지만, 그 시각에 오는 빨강은 전부 거짓말이다.
$OPTIONAL_TASKS = @("OY_TrafficLight")

Write-Host "=== 컷오버 1단계: 멈추기 ===" -ForegroundColor Cyan
Write-Host "시각: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') KST`n"

# ── 끄기 전 상태를 남긴다 ─────────────────────────────
$state = @{}
$missing = @()
foreach ($n in $TASKS) {
    $t = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue
    if (-not $t) { $missing += $n; continue }
    $state[$n] = $t.State.ToString()
}
# 선택 작업은 있을 때만 멈춘다. 없는 것은 빠뜨린 게 아니다.
foreach ($n in $OPTIONAL_TASKS) {
    $t = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue
    if ($t) {
        $state[$n] = $t.State.ToString()
        Write-Host "   선택 작업 발견 — $n 도 같이 멈춘다" -ForegroundColor DarkGray
    }
}
if ($missing) {
    Write-Host "!! 스케줄러에 없는 작업 $($missing.Count)개 — $($missing -join ', ')" -ForegroundColor Red
    Write-Host "!! 이름이 바뀌었거나 지워졌다. 그대로 두면 그 수집기는 안 꺼진 채" -ForegroundColor Red
    Write-Host "!! 덤프가 돌고, 그 데이터는 새 DB 에 없다." -ForegroundColor Red
    Write-Host "!! 확인하고 `$TASKS 를 고쳐라. 알고 넘어가려면 -Force 를 줘라.`n" -ForegroundColor Yellow
    if (-not $Force) { exit 1 }
    Write-Host "   -Force 다. 위 $($missing.Count)개를 빼고 진행한다.`n" -ForegroundColor Yellow
}

# ── 반대 방향도 본다: $TASKS 에 없는 우리 작업이 스케줄러에 있나 ──
# 위 점검은 '적어 둔 이름이 사라졌나' 만 본다. 나중에 수집기를 하나 더 걸면
# 이 목록에 안 적히고, 그러면 컷오버 날 혼자 살아남아 옛 DB 에 쓴다.
# 그 데이터는 새 DB 에 없다. 목록이 손으로 관리되는 한 반드시 어긋나므로
# 기계가 대조한다. 남의 DB 를 쓰는 CmsLab_*/CMSLab_* 는 일부러 뺀다.
$known = [System.Collections.Generic.HashSet[string]]::new(
    [string[]]($TASKS + $NO_DB_TASKS + $OPTIONAL_TASKS), [System.StringComparer]::OrdinalIgnoreCase)
$strays = @(Get-ScheduledTask -ErrorAction SilentlyContinue |
            Where-Object { $_.TaskName -match '^(OY_|CP_|Naver_)' -and
                           $_.TaskName -notlike 'CmsLab_*' -and
                           -not $known.Contains($_.TaskName) } |
            Select-Object -ExpandProperty TaskName | Sort-Object)
if ($strays) {
    Write-Host "!! `$TASKS 에 없는 우리 작업 $($strays.Count)개 — $($strays -join ', ')" -ForegroundColor Red
    Write-Host "!! 이대로 두면 컷오버 중에도 돌면서 옛 DB 에 쓴다." -ForegroundColor Red
    Write-Host "!! `$TASKS 에 추가해라. 우리 것이 아니라면 -Force 로 넘겨라.`n" -ForegroundColor Yellow
    if (-not $Force) { exit 1 }
    Write-Host "   -Force 다. 위 $($strays.Count)개를 남겨 둔 채 진행한다.`n" -ForegroundColor Yellow
}

Write-Host "① 작업 스케줄러 정지 — 대상 $($state.Count)개"
foreach ($n in $state.Keys | Sort-Object) {
    Write-Host ("   {0,-24} 현재:{1}" -f $n, $state[$n])
}
Write-Host ""

$failed  = @()
$okCount = 0

if ($PSCmdlet.ShouldProcess("수집기 $($state.Count)개", "정지")) {
    # 재실행일 때 '원래 상태' 를 덮어쓰면 안 된다. 이미 꺼 놓은 것이 Disabled 로
    # 기록되면 cutover_resume.ps1 이 '원래 꺼져 있었다' 로 보고 안 켠다.
    if (Test-Path $STATE) {
        $prev = Get-Content $STATE -Encoding utf8 -Raw | ConvertFrom-Json
        foreach ($p in $prev.PSObject.Properties) { $state[$p.Name] = $p.Value }
        Write-Host "   기존 상태 파일을 살린다 (재실행): $STATE" -ForegroundColor Yellow
        Write-Host "   처음부터 다시 받으려면 이 파일을 지우고 실행해라." -ForegroundColor Yellow
    }
    $state | ConvertTo-Json | Out-File -FilePath $STATE -Encoding utf8
    Write-Host "   끄기 전 상태 저장: $STATE" -ForegroundColor Green

    foreach ($n in $state.Keys) {
        # 돌고 있는 인스턴스를 먼저 끊는다. Disable 만으로는 실행 중인 건 안 멈춘다.
        Stop-ScheduledTask    -TaskName $n -ErrorAction SilentlyContinue
        Disable-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue | Out-Null
    }
    Start-Sleep -Seconds 3

    # ── 껐다고 믿지 않는다. 다시 읽어서 센다 ──────────────────
    # 위 Disable 은 -ErrorAction SilentlyContinue 라 실패해도 조용하다.
    # 예전에는 여기서 바로 "$($state.Count)개 정지" 를 슬랙에 보냈는데,
    # 그 숫자는 '꺼진 수' 가 아니라 '끄려고 시도한 수' 라 항상 23이었다.
    # 하나도 안 꺼져도 23이 찍혔다. 그리고 그 슬랙이 위시켓한테 덤프 시작 신호다.
    foreach ($n in $state.Keys) {
        $t = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue
        if ($t -and $t.State.ToString() -eq "Disabled") { $okCount++ }
        else { $failed += ("{0}({1})" -f $n, $(if ($t) { $t.State } else { "없음" })) }
    }
    $color = if ($failed) { "Red" } else { "Green" }
    Write-Host ("`n   정지 확인: {0}/{1} 꺼짐" -f $okCount, $state.Count) -ForegroundColor $color
    if ($failed) {
        Write-Host "   !! 안 꺼진 것 $($failed.Count)개: $($failed -join ', ')" -ForegroundColor Red
        Write-Host "   !! 이대로 덤프를 시작하면 그 수집기가 버려질 옛 DB 에 쓴다." -ForegroundColor Red
        Write-Host "   !! 손으로 끄고 이 스크립트를 다시 돌려라 (상태 파일은 보존된다)." -ForegroundColor Red
    }

    # ② Slack 봇 포함, 남아 있는 파이썬 프로세스 확인
    #
    # ⚠️ 예전에는 Get-Process python | Where Path -like "$REPO*" 로 걸렀다.
    #    그런데 venv\Scripts\python.exe 는 리디렉터라서 실제 인터프리터는
    #    C:\Program Files\Python312\python.exe 로 뜬다 = 경로로는 우리 것인 줄 모른다.
    #    2026-11-20 실측: 슬랙 봇 프로세스 2개 중 1개만 잡혔다.
    #    부모만 죽이고 "없음" 을 보면 자식이 DB 에 붙은 채 남는다.
    #    그래서 레포에서 뜬 것 + 그 자손까지 따라간다.
    #    (레포 경로로 시작한 것만 뿌리로 잡는다. loki_project 쪽은 안 건드린다.)
    $pyAll = @(Get-CimInstance Win32_Process -Filter "Name='python.exe' OR Name='pythonw.exe'" -ErrorAction SilentlyContinue)
    $ours  = @{}
    foreach ($p in $pyAll) {
        if ($p.ExecutablePath -like "$REPO*" -or "$($p.CommandLine)" -like "*$REPO*") {
            $ours[[int]$p.ProcessId] = $p
        }
    }
    for ($i = 0; $i -lt 5; $i++) {          # 자손까지 (리디렉터 → 실제 인터프리터)
        $added = 0
        foreach ($p in $pyAll) {
            if (-not $ours.ContainsKey([int]$p.ProcessId) -and $ours.ContainsKey([int]$p.ParentProcessId)) {
                $ours[[int]$p.ProcessId] = $p; $added++
            }
        }
        if ($added -eq 0) { break }
    }
    $left = @($ours.Values | Sort-Object ProcessId)
    if ($left.Count -gt 0) {
        Write-Host "`n② 아직 도는 수집 프로세스 $($left.Count)개:" -ForegroundColor Yellow
        $left | ForEach-Object {
            Write-Host "   PID $($_.ProcessId)  (부모 $($_.ParentProcessId))  $($_.ExecutablePath)"
        }
        Write-Host "   부모만 죽이면 자식이 남는다. 아래로 한꺼번에 끊어라:" -ForegroundColor Yellow
        Write-Host "   Stop-Process -Id $(($left | ForEach-Object { $_.ProcessId }) -join ',') -Force" -ForegroundColor Yellow
    } else {
        Write-Host "`n② 도는 수집 프로세스 없음 (Slack 봇 포함, 자식 프로세스까지 확인)" -ForegroundColor Green
    }

    # ── 스풀: 멈춘 동안 순위·프로모션을 파일로 받는다 ──
    $spoolAct = New-ScheduledTaskAction -Execute "$PYTHON" `
        -Argument "-m collector.spool collect" -WorkingDirectory $REPO
    $spoolTrg = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) `
        -RepetitionInterval (New-TimeSpan -Hours 1)
    $spoolPr  = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
    $spoolSt  = New-ScheduledTaskSettingsSet -StartWhenAvailable `
        -ExecutionTimeLimit (New-TimeSpan -Minutes 20) -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName "OY_SpoolCollect" -Action $spoolAct -Trigger $spoolTrg `
        -Principal $spoolPr -Settings $spoolSt -Force `
        -Description "컷오버 동안 순위·프로모션을 로컬에 보관. cutover_resume.ps1 이 지운다." | Out-Null
    Write-Host "`n   스풀 수집 등록: OY_SpoolCollect (매시) — DB 없이 파일로 쌓는다" -ForegroundColor Green

    # 슬랙에 '완료' 를 보내는 조건은 '전부 꺼졌을 때' 하나뿐이다.
    # 이 메시지를 보고 사람이 위시켓에 덤프 시작을 알린다.
    if ($failed) {
        Send-Slack (":rotating_light: *[OY] 컷오버 1단계 미완* — $okCount/$($state.Count) 만 정지" +
                    "`n안 꺼진 것: $($failed -join ', ')" +
                    "`n*위시켓에 덤프 시작을 알리지 마라.*" +
                    "`n$(Get-Date -Format 'yyyy-MM-dd HH:mm') KST")
    } else {
        Send-Slack (":octagonal_sign: *[OY] 컷오버 1단계 완료* — 수집기 $okCount개 전부 정지 확인, 스풀 가동" +
                    "`n$(Get-Date -Format 'yyyy-MM-dd HH:mm') KST")
    }
}

Write-Host ""
Write-Host "=== 남은 것은 손으로 ===" -ForegroundColor Cyan
Write-Host "③ 대시보드 재검증 엔드포인트 차단"
Write-Host "   /api/revalidate 는 AI 캐시를 DB에 쓴다. 덤프 중에 돌면 행 수가 틀어진다."
Write-Host "   호스팅(Vercel 또는 EC2) 환경변수에서 REVALIDATE_SECRET 을 비우고 재배포하거나,"
Write-Host "   대시보드를 통째로 내린다. 끝나면 되돌린다."
Write-Host ""
if ($WhatIfPreference) {
    Write-Host "④ (리허설이다. ①②는 실행되지 않았다 — 정지도, 정지 확인도, 프로세스" -ForegroundColor Yellow
    Write-Host "   점검도 전부 ShouldProcess 블록 안이라 -WhatIf 로는 안 돈다." -ForegroundColor Yellow
    Write-Host "   여기까지 깨끗한 건 '대상 목록이 맞다' 는 뜻이지 '정지가 된다' 가 아니다.)" -ForegroundColor Yellow
    Write-Host ""
    exit 0
}

if ($failed) {
    Write-Host "④ ⛔ 아직 아무것도 남기지 마라." -ForegroundColor Red
    Write-Host "   안 꺼진 수집기 $($failed.Count)개가 있다: $($failed -join ', ')" -ForegroundColor Red
    Write-Host "   손으로 끄고 이 스크립트를 다시 돌려라. 이미 꺼진 것은 그대로 둔다."
    Write-Host ""
    exit 1
}

Write-Host "④ 이관 슬랙방에 아래를 남긴다 — 이걸 남겨야 위시켓이 덤프를 시작한다:" -ForegroundColor Yellow
Write-Host ""
Write-Host "   market_monitor ①~③ 완료했습니다."
Write-Host "   - 작업 스케줄러 수집기 $okCount개 정지 (올리브영 13 + 쿠팡 8 + 네이버 2)"
Write-Host "   - Slack 봇 정지"
Write-Host "   - 대시보드 재검증 엔드포인트 차단"
Write-Host "   덤프 시작하셔도 됩니다."
Write-Host ""
Write-Host "복원 끝나면: python scripts\cutover_verify.py compare  →  .\cutover_resume.ps1"
