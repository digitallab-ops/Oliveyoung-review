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

## 모르는 것을 초록으로 두지 않는다

이 스크립트가 지켜야 할 단 하나의 성질이다. 판정에 필요한 것을 못 구했으면
초록이 아니라 **판정 불가(빨강)** 이고, 종료 코드도 다르다.

    0  판정을 마쳤고 전송도 됐다 (빨강이어도 0 — 보고하는 게 일이다)
    2  판정 불가 — 파수꾼이 못 돌았거나, 출력이 깨졌거나, 작업 목록을 못 읽었다
    3  판정은 했는데 전송에 실패했다 (아무도 그 보고를 못 봤다)

## 점검을 새로 하지 않는다

판정 기준은 이미 두 군데에 있고, 그 둘을 그대로 읽기만 한다.
  - 데이터가 들어왔나      → collector/sentinel.py 의 CHECKS (`--json` 으로 받는다)
  - 작업이 성공했나        → _common.ps1 의 Get-OyTaskStatus (task_guard 와 같은 함수)
점검 체계를 한 벌 더 만들면 반드시 어긋난다 — 신호등은 초록인데 파수꾼은
울리는 식으로. 여기서 하는 일은 **모아서 색을 매기고 한 통으로 보내는 것**뿐이다.

## '안 돈 회차' 는 결과 코드로는 안 보인다

작업이 예정 시각에 아예 뜨지 않으면 결과 코드는 **어제 성공한 0 그대로**다.
그래서 코드만 보면 초록이다. 트리거를 해석하는 대신, 지난 회차에 본
'다음 실행 예정' 시각을 파일에 적어 두고 이번 회차에 대조한다
(logs\traffic_light_state.json). 그 시각이 지났는데 마지막 실행이 그보다
이르면 그 회차는 그냥 안 돈 것이다. 스케줄을 바꿔도 따라온다 —
단일 출처는 여전히 작업 스케줄러다.

## 색

  🔴 수집이 멈췄거나 신선도가 기준을 넘었다 · 작업이 실패·중단·미실행이다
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

$now  = Get-Date
$nowS = $now.ToString('yyyy-MM-dd HH:mm')
$ICON = @{ red = '🔴'; yellow = '🟡'; green = '🟢' }
$RULE = '─' * 20

# 한 통에 들어갈 최대 줄 수. 스무 줄 넘는 알림은 아무도 안 읽는다.
$MAX_LINES = 14

# 파수꾼이 이 시간을 넘기면 끊는다. DB 잠금이나 응답 없음으로 멈추면
# 신호등이 전송에도 종료에도 영영 도달하지 못한다 — 그게 제일 조용한 고장이다.
$SENTINEL_TIMEOUT_MIN = 5

# '예정 시각에 안 돌았다' 를 판정할 때 봐 줄 여유. 방금 뜬 작업과 안 뜬 작업을
# 가른다. 신호등을 다른 작업의 트리거 시각(:10 등)에 바로 붙여 등록하면
# 이 여유로도 모자라니, 등록 시각은 비켜서 잡는다 (HANDOVER 3-1).
$MISSED_GRACE_MIN = 15

# 이보다 오래 '실행 중' 이면 멈춘 것으로 본다. 가장 긴 수집기(경쟁사)가 120분이다.
$STUCK_HOURS = 4

$STATE_FILE = "$LOG_DIR\traffic_light_state.json"

if (-not (Test-Path $LOG_DIR)) { New-Item -ItemType Directory -Path $LOG_DIR | Out-Null }

# 보고는 보내기 전에 먼저 파일에 남긴다. 전송이 실패해도 무엇을 보려 했는지는 남는다.
function Write-LightLog([string]$text) {
    $f = "$LOG_DIR\traffic_light_$(Get-Date -Format 'yyyyMMdd').log"
    "[$nowS]`n$text`n" | Out-File -Append -Encoding UTF8 $f
}

# 전송 성공 여부를 돌려준다. -DryRun 이면 보내지 않고 $true.
function Out-Light([string]$text) {
    if ($DryRun) {
        Write-Host "--- DRY RUN: 슬랙으로 보내지 않는다 ---" -ForegroundColor Yellow
        Write-Host $text
        return $true
    }
    Write-LightLog $text
    $sent = Send-SlackResult $text
    if (-not $sent) {
        Write-LightLog "!! 위 보고를 슬랙으로 보내지 못했다."
        Write-Host "!! 슬랙 전송 실패 — 보고는 로그에만 남았다." -ForegroundColor Red
    }
    return $sent
}

# 판정 불가. 침묵하지 않는다 — 조용히 넘어가면 신호등이 바로 그
# '안 와서 모르는' 상태가 된다. 보내고 2 로 끝낸다.
function Exit-Unknown([string]$what, [string]$how) {
    $msg = ("$($ICON.red) *[OY] 수집 신호등 — 판정 불가*`n$nowS KST`n$RULE`n" +
            "$($ICON.red) $what`n     ↳ $how")
    $null = Out-Light $msg
    exit 2
}

# ── ① 파수꾼 점검 결과 ──────────────────────────────────
$outFile = "$LOG_DIR\_tl_sentinel_$PID.json"
$errFile = "$LOG_DIR\_tl_sentinel_$PID.err"
$raw = $null
$err = $null
try {
    if (-not (Test-Path $PYTHON)) { throw "파이썬이 없다: $PYTHON" }
    $proc = Start-Process -FilePath $PYTHON `
        -ArgumentList "-u -m collector.sentinel --json" `
        -WorkingDirectory $REPO `
        -RedirectStandardOutput $outFile -RedirectStandardError $errFile `
        -NoNewWindow -PassThru
    $null = $proc.Handle    # 이걸 잡아 둬야 종료 후에도 ExitCode 를 준다
    if (-not $proc.WaitForExit($SENTINEL_TIMEOUT_MIN * 60 * 1000)) {
        & taskkill.exe /PID $proc.Id /T /F 2>&1 | Out-Null
        $proc.WaitForExit(10000) | Out-Null
        $err = "${SENTINEL_TIMEOUT_MIN}분을 넘겨 강제 종료했다 — DB 잠금이나 응답 없음을 의심하라"
    } elseif ($proc.ExitCode -ne 0) {
        $tail = ''
        if (Test-Path $errFile) {
            $tail = (Get-Content $errFile -Encoding UTF8 -ErrorAction SilentlyContinue |
                     Select-Object -Last 1) -join ''
        }
        $err = "파수꾼이 exit=$($proc.ExitCode) 로 끝났다. $tail"
    } else {
        $raw = Get-Content $outFile -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
    }
} catch {
    $err = "$_"
} finally {
    Remove-Item $outFile, $errFile -Force -ErrorAction SilentlyContinue
}

if ($err) {
    Exit-Unknown "파수꾼을 못 돌렸다 — $err" `
        ("오늘 수집 상태를 **아무것도 모른다**. $REPO 에서 " +
         "``venv\Scripts\python.exe -m collector.sentinel`` 을 직접 돌려 보라")
}

# 출력이 비었거나 모양이 다르면 '점검 결과 0건' 이다. 그걸 통과시키면
# 점검이 통째로 빠진 날이 초록으로 나간다.
$data = $null
try { $data = $raw | ConvertFrom-Json } catch { $data = $null }
if (-not $data) {
    Exit-Unknown "파수꾼 출력을 읽지 못했다 (비었거나 JSON 이 아니다)" `
                 "``python -m collector.sentinel --json`` 출력을 직접 확인하라"
}
if (-not ($data.PSObject.Properties.Name -contains 'rows')) {
    Exit-Unknown "파수꾼 출력에 rows 가 없다" "sentinel.py 의 --json 출력 형식이 바뀌었나?"
}
$checkRows = @($data.rows)
# expected 는 파수꾼이 '내가 돌리기로 한 점검 수' 로 적어 보낸다. 여기서 세지
# 않는다 — 숫자를 박아 두면 점검을 늘린 날 조용히 어긋난다.
$expected = 0
if ($data.PSObject.Properties.Name -contains 'expected') { $expected = [int]$data.expected }
if ($checkRows.Count -eq 0) {
    Exit-Unknown "파수꾼이 점검을 한 건도 안 돌렸다" "CHECKS 가 비었거나 단계 이름이 안 맞는다"
}
if ($expected -gt 0 -and $checkRows.Count -lt $expected) {
    Exit-Unknown "점검이 모자라게 들어왔다 — $($checkRows.Count)/$expected 건" `
                 "출력이 잘렸거나 점검이 도중에 끊겼다"
}
if (-not ($checkRows[0].PSObject.Properties.Name -contains 'color')) {
    Exit-Unknown "점검 행에 color 가 없다" "sentinel.py 의 --json 출력 형식이 바뀌었나?"
}

# ── ② 작업 스케줄러 결과 ────────────────────────────────
# 데이터가 들어왔는지(①)와 작업이 성공했는지는 다른 질문이다. 2026-12-02 에
# CP_* 8개가 전부 결과 1 이었는데 데이터는 아직 신선해서 ① 은 조용했다.
$jobs = @()
try {
    $jobs = @(Get-OyTaskStatus)
} catch {
    Exit-Unknown "작업 스케줄러를 못 읽었다 — $_" `
                 "관리자 권한으로 도는지 확인하라 (등록 시 SYSTEM/Highest)"
}
if ($jobs.Count -eq 0) {
    Exit-Unknown "작업 스케줄러에서 우리 작업을 하나도 못 찾았다" `
                 "이름 규칙(_common.ps1 의 `$OY_TASK_RE)이 바뀌었거나 전부 지워졌다"
}

# ── ③ 지난 회차와 대조 — '안 돈 회차' 는 결과 코드에 안 남는다 ──────
$prev = @{}
$firstRun = $true
if (Test-Path $STATE_FILE) {
    try {
        $saved = Get-Content $STATE_FILE -Raw -Encoding UTF8 | ConvertFrom-Json
        foreach ($p in $saved.PSObject.Properties) { $prev[$p.Name] = [datetime]$p.Value }
        $firstRun = $false
    } catch {
        # 깨졌으면 이번 회차를 기준으로 다시 만든다. 판정만 한 번 쉰다.
        $prev = @{}
    }
}

# ── ④ 모아서 색을 매긴다 ────────────────────────────────
$bad = @()   # @{ Color; Head; Hint }
function Add-Bad([string]$color, [string]$head, [string]$hint) {
    $script:bad += [PSCustomObject]@{ Color = $color; Head = $head; Hint = $hint }
}

foreach ($r in $checkRows) {
    if ($r.color -eq 'green') { continue }
    Add-Bad $r.color "$($r.label) — $($r.note)" $r.hint
}

$JOB_HINT = 'logs\ 의 해당 수집기 로그를 보라. 반복되면 scripts\task_guard.ps1 -Apply'
foreach ($j in $jobs) {
    # 한 작업에서 처음 걸린 것 하나만 말한다. 같은 작업으로 줄을 세 개 채우면
    # 다른 작업이 $MAX_LINES 밖으로 밀린다.
    if ($j.Class -eq 'disabled') {
        Add-Bad 'red' "작업 꺼짐 $($j.Name) — 비활성화돼 있다" `
                '컷오버 뒤 cutover_resume.ps1 을 안 돌렸거나, 손으로 끈 채로 뒀다'
        continue
    }
    if ($j.Class -eq 'failed') {
        Add-Bad 'red' "작업 실패 $($j.Name) — $($j.When) 결과=$($j.Code)" $JOB_HINT
        continue
    }
    if ($j.Class -eq 'never') {
        Add-Bad 'yellow' "작업 미실행 $($j.Name) — 한 번도 안 돌았다" `
                '방금 등록했으면 첫 회차 뒤에 사라진다. 아니면 트리거를 확인하라'
        continue
    }
    if ($j.Class -eq 'killed') {
        Add-Bad 'yellow' "작업 중단 $($j.Name) — $($j.When) 강제 종료됨(267014)" `
                '사람이 끊었거나 제한 시간에 걸렸다'
        continue
    }

    # 여기서부터는 결과 코드가 멀쩡한 작업이다. 그래도 '안 떴을' 수 있다.
    if ($j.State -eq 'Running' -and $j.LastRun -and
        $j.LastRun -lt $now.AddHours(-$STUCK_HOURS)) {
        Add-Bad 'red' ("작업 멈춤 $($j.Name) — $($j.When) 부터 ${STUCK_HOURS}시간 넘게 실행 중") `
                '프로세스가 걸렸다. 작업을 끊고 로그에서 마지막 줄을 보라'
        continue
    }
    if (-not $j.NextRun) {
        # 부팅·로그온으로만 뜨는 작업은 기계가 켜져 있는 동안 예정이 원래 비어
        # 있다. 그런 작업까지 울리면 매일 거짓 빨강이 하나 붙박이로 생긴다.
        if ($j.TimeTrig) {
            Add-Bad 'red' "작업 예정 없음 $($j.Name) — 다음 실행 예정이 비어 있다" `
                    '시각 트리거가 있는데 예정이 안 잡혔다. 만료됐는지 보라 — 이대로면 영영 안 돈다'
        }
        continue
    }
    if ($j.NextRun -lt $now.AddMinutes(-$MISSED_GRACE_MIN)) {
        Add-Bad 'red' ("작업 밀림 $($j.Name) — 예정 $($j.NextRun.ToString('MM-dd HH:mm')) 이 지났는데 안 떴다") `
                '스케줄러가 다음 회차를 못 잡고 있다'
        continue
    }
    $p = $prev[$j.Name]
    if ($p -and $p -lt $now.AddMinutes(-$MISSED_GRACE_MIN) -and
        ((-not $j.LastRun) -or $j.LastRun -lt $p)) {
        Add-Bad 'red' ("작업 미실행 $($j.Name) — 예정 $($p.ToString('MM-dd HH:mm')) 회차가 안 돌았다") `
                ("마지막 실행은 $($j.When) 다. 그 시각에 기계가 꺼져 있었는지, " +
                 '트리거가 바뀌었는지 보라')
        continue
    }
}

# 지난 회차에는 있었는데 이번에 사라진 작업. 지워지거나 이름이 바뀌면
# '목록에 없으니 정상' 으로 조용해진다 — 그게 제일 안 보이는 고장이다.
$seen = @{}
foreach ($j in $jobs) { $seen[$j.Name] = $true }
$gone = @($prev.Keys | Where-Object { -not $seen[$_] } | Sort-Object)
if ($gone.Count -gt 0) {
    # 한 줄에 하나씩 쓰면 이름 규칙이 바뀐 날 28줄이 되고, 진짜 수집 장애가
    # $MAX_LINES 밖으로 통째로 밀린다. 여럿이면 묶어서 한 줄로 말한다.
    if ($gone.Count -le 3) {
        foreach ($name in $gone) {
            Add-Bad 'red' "작업 사라짐 $name — 스케줄러에서 없어졌다" `
                    '지워졌거나 이름이 바뀌었다. 이대로면 그 수집기는 영영 안 돈다'
        }
    } else {
        Add-Bad 'red' "작업 사라짐 $($gone.Count)개 — $($gone -join ', ')" `
                ('한꺼번에 여러 개가 없어졌다. 이름 규칙(_common.ps1 의 `$OY_TASK_RE)이 ' +
                 '바뀌었는지부터 보라 — 그게 아니면 그 수집기들은 영영 안 돈다')
    }
}

# ── ⑤ 이번 회차 상태를 남긴다 ───────────────────────────
# 판정에 성공한 회차만 적는다. 못 읽은 회차를 기준으로 덮어쓰면 다음 회차의
# 대조가 의미를 잃는다 (위 Exit-Unknown 은 여기 오기 전에 끝낸다).
# -DryRun 은 아무것도 바꾸지 않는다. 여기서 상태를 덮어쓰면 '보기만 했는데
# 다음 회차 판정 기준이 움직이는' 일이 생긴다.
$state = @{}
foreach ($j in $jobs) {
    if ($j.NextRun) { $state[$j.Name] = $j.NextRun.ToString('o') }
}
try {
    if (-not $DryRun) { $state | ConvertTo-Json | Out-File -FilePath $STATE_FILE -Encoding UTF8 }
} catch {
    Add-Bad 'yellow' "다음 회차 대조용 상태를 못 적었다 — $_" `
            "$STATE_FILE 에 쓸 수 있는지 확인하라. 이대로면 '안 돈 회차' 를 못 잡는다"
}

# ── ⑥ 한 통으로 보낸다 ──────────────────────────────────
$nRed    = @($bad | Where-Object { $_.Color -eq 'red' }).Count
$nYellow = @($bad | Where-Object { $_.Color -eq 'yellow' }).Count
$nCheck  = $checkRows.Count
$nJob    = $jobs.Count

$note = ''
if ($firstRun) {
    $note = "`n_첫 회차라 '예정 회차 미실행' 판정은 다음 회차부터 유효합니다._"
}

if ($bad.Count -eq 0) {
    $sent = Out-Light ("$($ICON.green) *[OY] 수집 신호등 — 전부 정상*`n" +
                       "$nowS KST`n" +
                       "점검 ${nCheck}개 · 작업 ${nJob}개 — 전부 제때 돌았고 받은 양도 기준 위입니다." +
                       $note)
    if (-not $sent) { exit 3 }
    exit 0
}

# 빨강 먼저. 급한 것이 아래로 밀리면 안 본다.
# 같은 색 안에서는 이름순 — 순서가 매일 흔들리면 어제와 뭐가 달라졌는지 못 읽는다.
$order = @{ red = 0; yellow = 1 }
$sorted = $bad | Sort-Object @{ Expression = { $order[$_.Color] } }, @{ Expression = { $_.Head } }

$lines = @()
foreach ($b in ($sorted | Select-Object -First $MAX_LINES)) {
    $lines += "$($ICON[$b.Color]) *$($b.Head)*"
    if ($b.Hint) { $lines += "     ↳ $($b.Hint)" }
}
if ($bad.Count -gt $MAX_LINES) { $lines += "… 그 외 $($bad.Count - $MAX_LINES)건" }

$worst = $ICON.yellow
if ($nRed -gt 0) { $worst = $ICON.red }

$head = ("$worst *[OY] 수집 신호등 — 손봐야 할 것 $($bad.Count)건*`n" +
         "$nowS KST · $($ICON.red) $nRed · $($ICON.yellow) $nYellow " +
         "(점검 ${nCheck}개 · 작업 ${nJob}개)")
$tail = ("$RULE`n" +
         "$($ICON.red) 은 수집입니다 — 멈춘 날의 데이터는 영영 복구되지 않습니다.`n" +
         "$($ICON.yellow) 은 다시 돌리면 복구되거나, 아직 기준에 닿지 않은 경고입니다.`n" +
         "자세히: ``venv\Scripts\python.exe -m collector.sentinel <단계>``" + $note)

$sent = Out-Light ($head + "`n" + $RULE + "`n" + ($lines -join "`n") + "`n" + $tail)

# 빨강을 찾아도 0 으로 끝낸다. 보고하는 게 이 스크립트의 일이지 실패한 게 아니다.
# 비0 으로 끝내면 작업 스케줄러에 매일 실패로 남고, task_guard 가 그걸 또 울린다.
# 아무도 못 본 보고(전송 실패)만 3 으로 끝낸다 — 그건 진짜 고장이다.
if (-not $sent) { exit 3 }
exit 0
