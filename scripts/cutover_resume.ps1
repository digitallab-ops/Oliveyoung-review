<#
2026-12-19(토) 컷오버 — 2단계: 되돌리기.

cutover_stop.ps1 이 멈춘 것을 다시 켜고, 멈춘 동안 스풀이 받아 둔
순위·프로모션을 새 DB 에 밀어 넣는다.

순서가 중요하다:
  (1) 스풀 flush 를 먼저 한다. 수집기를 먼저 켜면 같은 시각 데이터를 두고
      경쟁하게 되고, 실패했을 때 '스풀 탓인지 수집기 탓인지' 가 안 갈린다.
  (2) 그 다음 수집기를 cutover_stop.ps1 이 적어 둔 '원래 상태' 로 되돌린다.
      전부 Enabled 로 켜지 않는다 — 원래 꺼져 있던 게 있으면 그대로 둬야 한다.

실행 전에 DATABASE_URL 이 새 RDS 를 가리키는지 확인해라. 옛 DB 를 가리킨 채
flush 하면 버려질 DB 에 데이터를 넣는 것이다.

    .\cutover_resume.ps1 -WhatIf   # 대상만 보여준다
    .\cutover_resume.ps1           # 2단계 (1파 검증 → 나머지)
    .\cutover_resume.ps1 -All      # 단계 없이 전부 켠다
    .\cutover_resume.ps1 -Move     # 이사·재부팅 복구용 (아래 참고)

-Move 는 왜 있나:
  이 스크립트는 DATABASE_URL 이 아직 supabase 면 실행을 거부한다. 컷오버 때는
  '주소 안 바꾸고 재개하는 사고' 를 막는 옳은 장치다. 그런데 사옥 이사(2026-12-07)
  처럼 DB 는 그대로인데 PC 만 껐다 켜는 경우에도 똑같이 걸려서 재개를 못 한다.
  -Move 를 주면 그 검사를 건너뛴다. DB 가 안 바뀌었으니 1파 검증도 의미가 없어
  같이 건너뛴다 — 즉 이사 때는 -Move 하나만 주면 된다.
#>
[CmdletBinding(SupportsShouldProcess)]
param(
    # 1파 검증을 건너뛰고 전부 켠다. 리허설·롤백 때만 쓴다.
    [switch]$All,

    # 이사·재부팅 복구용. DB 는 그대로이므로 DSN 검사와 1파 검증을 건너뛴다.
    [switch]$Move
)

# 저장소 위치를 박아 두면 옮기는 순간 전부 죽는다. 2026-12-01 에 그랬다 —
# 저장소만 옮기고 이 줄이 남아 09:22 이후 수집기가 _common.ps1 을 못 찾아
# 즉사했는데, 작업 스케줄러에는 로그만 쌓였다. 제 위치에서 구한다.
$REPO = Split-Path $PSScriptRoot -Parent
. "$REPO\scripts\_common.ps1"

$STATE = "$LOG_DIR\cutover_state.json"

# `python -m collector.spool` 은 현재 폴더에서 패키지를 찾는다. scripts\ 안에서
# 이 스크립트를 돌리면 ModuleNotFoundError 가 난다 — 레포 루트로 옮겨 둔다.
Set-Location $REPO

Write-Host "=== 컷오버 2단계: 되돌리기 ===" -ForegroundColor Cyan
Write-Host "시각: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') KST`n"

# ── 어느 DB 를 보고 있는지 먼저 보여준다 ──────────────
$dbLine = Get-Content "$REPO\.env" -Encoding UTF8 |
          Where-Object { $_ -match "^DATABASE_URL\s*=" } | Select-Object -First 1
if ($dbLine) {
    # 비밀번호는 찍지 않는다. 호스트만 본다.
    $host_ = if ($dbLine -match '@([^:/?]+)') { $Matches[1] } else { "(파싱 실패)" }
    Write-Host "현재 DATABASE_URL 호스트: $host_" -ForegroundColor Yellow
    if ($host_ -like "*supabase*" -and $Move) {
        Write-Host "  → 옛 Supabase 지만 -Move 다. DB 를 안 바꾸는 복구로 보고 진행한다." -ForegroundColor Yellow
    } elseif ($host_ -like "*supabase*") {
        Write-Host "  !! 아직 옛 Supabase 를 가리킨다. 교체하고 다시 실행해라." -ForegroundColor Red
        Write-Host "  !! 이사·재부팅 뒤 복구라면 -Move 를 줘라." -ForegroundColor Yellow
        if (-not $WhatIfPreference) { exit 1 }
    } elseif ($host_ -like "*rds.amazonaws.com*") {
        Write-Host "  → 새 RDS 다. 진행한다." -ForegroundColor Green
    }
}
Write-Host ""

# ── (1) 스풀 밀어 넣기 ────────────────────────────────
Write-Host "① 스풀 현황"
& $PYTHON -m collector.spool status

if ($PSCmdlet.ShouldProcess("스풀", "flush (새 DB 로 밀어 넣기)")) {
    Write-Host "`n   flush 시작..."
    & $PYTHON -m collector.spool flush
    if ($LASTEXITCODE -ne 0) {
        Write-Host "   !! flush 실패 (exit=$LASTEXITCODE)." -ForegroundColor Red
        Write-Host "   !! 권한 문제일 수 있다 — flush 는 init_db() 로 DDL 을 친다." -ForegroundColor Red
        Write-Host "   !! 앱 계정이 스키마 OWNER 가 아니면 여기서 막힌다. 위시켓에 요청." -ForegroundColor Red
        Write-Host "   !! 파일은 그대로 남아 있으니 권한 받고 다시 돌리면 된다." -ForegroundColor Yellow
        Send-Slack ":warning: *[OY] 컷오버 flush 실패* — 스풀 파일은 보존됨. 권한 확인 필요"
    } else {
        Write-Host "`n   flush 후 남은 것:"
        & $PYTHON -m collector.spool status
    }
}

# ── (2) 스풀 수집 작업 제거 ───────────────────────────
if (Get-ScheduledTask -TaskName "OY_SpoolCollect" -ErrorAction SilentlyContinue) {
    if ($PSCmdlet.ShouldProcess("OY_SpoolCollect", "제거")) {
        Unregister-ScheduledTask -TaskName "OY_SpoolCollect" -Confirm:$false
        Write-Host "`n② 스풀 수집 작업 제거: OY_SpoolCollect" -ForegroundColor Green
    }
} else {
    Write-Host "`n② OY_SpoolCollect 없음 (이미 제거됨)"
}

# ── (3) 수집기를 원래 상태로 ──────────────────────────
if (-not (Test-Path $STATE)) {
    Write-Host "`n!! 상태 파일이 없다: $STATE" -ForegroundColor Red
    Write-Host "!! cutover_stop.ps1 을 안 돌렸거나 파일이 지워졌다." -ForegroundColor Red
    Write-Host "!! 손으로 되돌려야 한다 — 어느 작업이 원래 켜져 있었는지 확인해라." -ForegroundColor Red
    exit 1
}

$state = Get-Content $STATE -Encoding utf8 | ConvertFrom-Json

# ⚠️ OY_ 13개는 전부 StartWhenAvailable = True 다 (2026-11-18 확인).
#    = "놓친 실행은 가능해지면 즉시 실행". 그래서 한꺼번에 켜면 컷오버 동안
#    밀린 실행들이 **동시에** 갓 복원된 RDS 로 쏟아진다. 연결 수도 문제지만,
#    그 상태로 뭔가 틀어지면 어느 수집기 탓인지 가릴 수가 없다.
#    CP_* 8개와 Naver_* 2개는 False 라 밀린 건 안 터진다 (2026-11-19 확인).
#    그래도 같은 DB 를 쓰니 순서는 똑같이 지킨다.
#
#    그래서 2단계로 켠다:
#      1파 — OY_RankCollector 하나만. 가볍고 매시 도니까 쓰기 검증에 제일 좋다.
#             여기서 멈추고 사람이 "새 DB 에 들어갔다" 를 확인한다.
#      2파 — 확인되면 나머지를 20초 간격으로 켠다.
#    -All 을 주면 단계를 건너뛰고 전부 켠다 (리허설이나 롤백 때 쓴다).

function Resume-Task([string]$name, [string]$was) {
    $t = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if (-not $t) {
        Write-Host ("   {0,-24} 없음 — 건너뜀" -f $name) -ForegroundColor Yellow
        return
    }
    if ($was -eq "Disabled") {
        Write-Host ("   {0,-24} 원래 꺼져 있었다 — 그대로 둔다" -f $name)
        return
    }
    if ($WhatIfPreference) {
        Write-Host ("   {0,-24} {1} -> 재개 예정 (WhatIf)" -f $name, $was)
        return
    }
    Enable-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue | Out-Null
    $now = (Get-ScheduledTask -TaskName $name).State
    $ok  = if ($now -ne "Disabled") { "OK" } else { "실패" }
    Write-Host ("   {0,-24} {1} -> {2}  {3}" -f $name, $was, $now, $ok)
}

$FIRST = "OY_RankCollector"
Write-Host "`n③ 수집기 복구 — 끄기 전 상태로 되돌린다"
$TOTAL = @($state.PSObject.Properties).Count
Write-Host "   (복구 대상 $TOTAL개. OY_ 13개는 '놓친 실행 즉시 실행' 이라 한꺼번에 켜면 쏟아진다)" -ForegroundColor Yellow

Write-Host "`n   [1파] $FIRST 만 먼저 켠다 — 쓰기 검증용"
$firstWas = $state.PSObject.Properties[$FIRST]
if ($firstWas) { Resume-Task $FIRST $firstWas.Value }

if (-not $All -and -not $Move -and -not $WhatIfPreference) {
    Write-Host ""
    Write-Host "   다음 정시에 $FIRST 가 돈다. 돈 뒤에 확인해라:" -ForegroundColor Cyan
    Write-Host "     python scripts\cutover_verify.py connections"
    Write-Host "     (또는 market_rankings 의 max(collected_at) 이 올라가는지)"
    Write-Host ""
    $ans = Read-Host "   새 DB 에 정상으로 들어갔나? 나머지 $($TOTAL - 1)개를 켠다 [y/N]"
    if ($ans -ne "y") {
        Write-Host "`n   중단. 확인 뒤 다시 실행하면 이어서 켠다." -ForegroundColor Yellow
        Write-Host "   (이미 켜진 것은 그대로 두고 나머지만 켜진다)"
        exit 0
    }
}

Write-Host "`n   [2파] 나머지 — 20초 간격"
foreach ($p in $state.PSObject.Properties) {
    if ($p.Name -eq $FIRST) { continue }
    Resume-Task $p.Name $p.Value
    if (-not $WhatIfPreference) { Start-Sleep -Seconds 20 }
}

if (-not $WhatIfPreference) {
    Send-Slack ":white_check_mark: *[OY] 컷오버 2단계 완료* — 스풀 반영, 수집기 재개`n$(Get-Date -Format 'yyyy-MM-dd HH:mm') KST"
}

Write-Host ""
Write-Host "=== 남은 확인 ===" -ForegroundColor Cyan
Write-Host " - 재검증 엔드포인트 차단을 풀었나 (REVALIDATE_SECRET 되돌리기 + 재배포)"
Write-Host " - rival 스케줄러도 재개했나"
Write-Host " - 대시보드가 뜨는가"
Write-Host " - python scripts\cutover_verify.py compare   (행 수·시퀀스 대사)"
Write-Host " - 다음 정시에 OY_RankCollector 가 도는지 본다"
Write-Host ""
Write-Host "롤백 판단 기한: 2026-12-22(화) 23:30 — 넘기면 못 되돌린다." -ForegroundColor Yellow
