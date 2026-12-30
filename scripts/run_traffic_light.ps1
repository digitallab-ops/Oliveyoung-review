#requires -Version 5.1
<#
수집 신호등 — 하루 한 번, 수집기 상태를 한 통으로 본다.

## 왜 만들었나

알림은 이미 많다. 수집기마다 완료/실패를 쏘고, 파수꾼은 점검이 깨질 때 쏘고,
작업 스케줄러 파수꾼은 작업이 실패할 때 쏜다. 그런데 **아무 일도 없을 때는
아무것도 안 온다.** 그래서 '전부 정상'과 '알림 체계가 죽어서 안 온다'가
화면상 똑같다 — 올영픽이 두 달간 조용히 죽어 있던 것이 정확히 그 모양이었다.

신호등은 **이상이 없어도 매일 한 통 보낸다.** 그 한 통이 "이 체계는 살아
있다"는 증거 노릇을 한다. 안 오면 그 자체가 신호다.

## 새로 점검하지 않는다

판정 기준은 이미 두 군데에 있고, 그 둘을 그대로 읽기만 한다.
  - 데이터가 들어왔나      → collector/sentinel.py 의 CHECKS (`--json` 으로 받는다)
  - 작업이 성공했나        → _common.ps1 의 Get-OyTaskStatus (task_guard 와 같은 것)
점검 체계를 한 벌 더 만들면 반드시 어긋난다 — 신호등은 초록인데 파수꾼은
울리는 식으로. 여기서 하는 일은 **모아서 색을 매기고 한 통으로 보내는 것**뿐이다.

## 색

  🔴 수집이 멈췄거나 신선도가 기준을 넘었다 · 작업이 실패했다
     → 그날 데이터는 영영 복구되지 않는다 (지나간 시각의 랭킹은 소급 수집이 안 된다)
  🟡 가공(이벤트·브리핑·분류·자사 완전성)이 깨졌다 · 아직 기준에 닿지는
     않았지만 바싹 붙었다 · 점검 자체가 못 돌아서 판정을 못 했다
     → 다시 돌리면 복구되거나, 아직 사고는 아니다
  🟢 기준 안쪽

쓰는 법
     .\run_traffic_light.ps1            # 슬랙으로 보낸다
     .\run_traffic_light.ps1 -DryRun    # 보내지 않고 메시지만 보여 준다
#>
[CmdletBinding()]
param([switch]$DryRun)

$ErrorActionPreference = 'Stop'
$REPO = Split-Path $PSScriptRoot -Parent
. "$REPO\scripts\_common.ps1"

$now = Get-Date -Format 'yyyy-MM-dd HH:mm'
$ICON = @{ red = '🔴'; yellow = '🟡'; green = '🟢' }
$RULE = '─' * 20

# 한 통에 들어갈 최대 줄 수. 스무 줄 넘는 알림은 아무도 안 읽는다.
$MAX_LINES = 14

function Out-Light([string]$text) {
    if ($DryRun) {
        Write-Host "--- DRY RUN: 슬랙으로 보내지 않는다 ---" -ForegroundColor Yellow
        Write-Host $text
        return
    }
    Send-Slack $text
    if (-not (Test-Path $LOG_DIR)) { New-Item -ItemType Directory -Path $LOG_DIR | Out-Null }
    $f = "$LOG_DIR\traffic_light_$(Get-Date -Format 'yyyyMMdd').log"
    "[$now]`n$text`n" | Out-File -Append -Encoding UTF8 $f
}

# ── ① 파수꾼 점검 결과 ──────────────────────────────────
# 파수꾼이 아예 못 돌면 그건 '이상 없음'이 아니다. 조용히 넘어가면
# 신호등이 바로 그 '안 와서 모르는' 상태가 된다. 빨강으로 알린다.
$raw = $null
$err = $null
Push-Location $REPO
try {
    $raw = & $PYTHON -m collector.sentinel --json
} catch {
    $err = "$_"
} finally {
    Pop-Location
}
if ($LASTEXITCODE -ne 0 -and -not $err) { $err = "파수꾼이 exit=$LASTEXITCODE 로 끝났다" }

$data = $null
if (-not $err) {
    try { $data = ($raw -join "`n") | ConvertFrom-Json }
    catch { $err = "파수꾼 출력을 읽지 못했다: $_" }
}
if ($err) {
    Out-Light ("$($ICON.red) *[OY] 수집 신호등 — 판정 불가*`n$now KST`n$RULE`n" +
               "$($ICON.red) 파수꾼을 못 돌렸다 — $err`n" +
               "     ↳ 오늘 수집 상태를 **아무것도 모른다**. " +
               "$REPO 에서 ``venv\Scripts\python.exe -m collector.sentinel`` 을 직접 돌려 보라")
    exit 2
}

# ── ② 작업 스케줄러 결과 ────────────────────────────────
# 데이터가 들어왔는지(①)와 작업이 성공했는지는 다른 질문이다. 2026-12-02 에
# CP_* 8개가 전부 결과 1 이었는데 데이터는 아직 신선해서 ① 은 조용했다.
$jobs = @()
$jobErr = $null
try { $jobs = @(Get-OyTaskStatus) } catch { $jobErr = "$_" }

# ── ③ 모아서 색을 매긴다 ────────────────────────────────
$bad = @()   # @{ color; head; hint }

foreach ($r in $data.rows) {
    if ($r.color -eq 'green') { continue }
    $bad += [PSCustomObject]@{
        Color = $r.color
        Head  = "$($r.label) — $($r.note)"
        Hint  = $r.hint
    }
}

foreach ($j in ($jobs | Where-Object { $_.Class -eq 'failed' })) {
    # 작업 실패는 늘 빨강이다. 그 작업이 무엇을 하든, 이번 차례는 안 돈 것이다.
    $bad += [PSCustomObject]@{
        Color = 'red'
        Head  = "작업 실패 $($j.Name) — $($j.When) 결과=$($j.Code)"
        Hint  = "logs\ 의 해당 수집기 로그를 보라. 반복되면 scripts\task_guard.ps1 -Apply"
    }
}
if ($jobErr) {
    $bad += [PSCustomObject]@{
        Color = 'yellow'
        Head  = "작업 스케줄러를 못 읽었다 — $jobErr"
        Hint  = '관리자 권한으로 도는지 확인 (-RunLevel Highest)'
    }
}

$nRed    = @($bad | Where-Object { $_.Color -eq 'red' }).Count
$nYellow = @($bad | Where-Object { $_.Color -eq 'yellow' }).Count
$nCheck  = @($data.rows).Count
$nJob    = $jobs.Count

# ── ④ 한 통으로 보낸다 ──────────────────────────────────
if ($bad.Count -eq 0) {
    Out-Light ("$($ICON.green) *[OY] 수집 신호등 — 전부 정상*`n" +
               "$now KST`n" +
               "점검 ${nCheck}개 · 작업 ${nJob}개 — 전부 제때 돌았고 받은 양도 기준 위입니다.")
    exit 0
}

# 빨강 먼저. 급한 것이 아래로 밀리면 안 본다.
$order = @{ red = 0; yellow = 1 }
$sorted = $bad | Sort-Object { $order[$_.Color] }

$lines = @()
foreach ($b in ($sorted | Select-Object -First $MAX_LINES)) {
    $lines += "$($ICON[$b.Color]) *$($b.Head)*"
    if ($b.Hint) { $lines += "     ↳ $($b.Hint)" }
}
if ($bad.Count -gt $MAX_LINES) { $lines += "… 그 외 $($bad.Count - $MAX_LINES)건" }

$worst = $ICON.yellow
if ($nRed -gt 0) { $worst = $ICON.red }

$head = ("$worst *[OY] 수집 신호등 — 손봐야 할 것 $($bad.Count)건*`n" +
         "$now KST · $($ICON.red) $nRed · $($ICON.yellow) $nYellow " +
         "(점검 ${nCheck}개 · 작업 ${nJob}개)")
$tail = ("$RULE`n" +
         "$($ICON.red) 은 수집입니다 — 멈춘 날의 데이터는 영영 복구되지 않습니다.`n" +
         "$($ICON.yellow) 은 다시 돌리면 복구되거나, 아직 기준에 닿지 않은 경고입니다.`n" +
         "자세히: ``venv\Scripts\python.exe -m collector.sentinel <단계>``")

Out-Light ($head + "`n" + $RULE + "`n" + ($lines -join "`n") + "`n" + $tail)

# 빨강을 찾아도 0 으로 끝낸다. 보고하는 게 이 스크립트의 일이지 실패한 게 아니다.
# 비0 으로 끝내면 작업 스케줄러에 매일 실패로 남고, task_guard 가 그걸 또 울린다.
# 신호등 자신이 깨졌을 때만 2 로 끝난다(위 exit 2).
exit 0
