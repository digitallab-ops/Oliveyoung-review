# 저장소 위치를 박아 두면 옮기는 순간 전부 죽는다. 2026-12-01 에 그랬다 —
# 저장소만 옮기고 이 줄이 남아 09:22 이후 수집기가 _common.ps1 을 못 찾아
# 즉사했는데, 작업 스케줄러에는 로그만 쌓였다. 제 위치에서 구한다.
$REPO    = Split-Path $PSScriptRoot -Parent
$PYTHON  = "$REPO\venv\Scripts\python.exe"
$LOG_DIR = "$REPO\logs"

$env:PYTHONUTF8       = "1"
$env:PYTHONIOENCODING = "utf-8"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

# 이번 실행에서 실패한 수집기 수. Invoke-Collector 가 올리고, 스크립트 끝의
# Exit-Collector 가 이 값을 종료 코드로 바꾼다.
#
# 왜 필요한가: powershell -File 은 스크립트가 exit 하지 않으면 무조건 0 을 돌려준다.
# 그래서 수집기가 traceback 으로 죽어도 작업 스케줄러에는 0x0(성공)으로 남았다.
# 2026-11-03 에 FAILED 가 23 건이었는데 기록은 전부 성공이었다.
$global:OY_FAILED = 0

function Exit-Collector {
    if ($global:OY_FAILED -gt 0) {
        Write-Host "[EXIT] 실패 $($global:OY_FAILED)건 — exit 1"
        exit 1
    }
    exit 0
}

function Get-Webhook {
    # .env 가 없으면 Get-Content 가 던진다. 호출부(수집기 알림)는 그걸 안 받으므로
    # 여기서 삼키고 빈 문자열로 돌려준다 — '웹훅이 없다' 와 같은 취급이다.
    try {
        $line = Get-Content "$REPO\.env" -Encoding UTF8 -ErrorAction Stop |
                Where-Object { $_ -match "^SLACK_WEBHOOK_URL\s*=" } |
                Select-Object -First 1
    } catch {
        return ""
    }
    if ($line) { return ($line -split "=", 2)[1].Trim() }
    return ""
}

# 보냈는지 못 보냈는지를 돌려준다. $true = 전송 성공.
#
# 왜 필요한가: 웹훅이 비었거나 URI 가 틀렸거나 망이 끊겨도 Send-Slack 은
# 조용히 돌아온다. 신호등이 그걸 모르면 '아무도 못 본 보고' 를 성공으로
# 끝내고, 결국 "안 오는 것 자체가 신호" 라는 이 체계의 전제가 무너진다.
function Send-SlackResult([string]$text) {
    $url = Get-Webhook
    if (-not $url) {
        Write-Host "[SLACK] 웹훅이 없다 (.env 의 SLACK_WEBHOOK_URL)"
        return $false
    }
    try {
        $body = [System.Text.Encoding]::UTF8.GetBytes(
            (ConvertTo-Json @{ text = $text } -Compress)
        )
        $req = [System.Net.HttpWebRequest]::Create($url)
        $req.Method      = "POST"
        $req.ContentType = "application/json; charset=utf-8"
        $req.Timeout     = 10000
        $stream = $req.GetRequestStream()
        $stream.Write($body, 0, $body.Length)
        $stream.Close()
        $resp = $req.GetResponse()
        $code = [int]$resp.StatusCode
        $resp.Close()
        if ($code -lt 200 -or $code -ge 300) {
            Write-Host "[SLACK] 전송 실패 — HTTP $code"
            return $false
        }
        return $true
    } catch {
        Write-Host "[SLACK] 전송 실패 — $_"
        return $false
    }
}

# 기존 호출부(수집기 알림)는 결과를 안 본다. 반환값이 출력 스트림으로 새면
# 로그와 요약이 더러워지므로 여기서 삼킨다.
function Send-Slack([string]$text) {
    $null = Send-SlackResult $text
}

# ── 작업 스케줄러 상태 ──────────────────────────────────
# task_guard.ps1(00:20)과 신호등(run_traffic_light.ps1)이 둘 다 이걸 쓴다.
# '어떤 코드가 실패인가' 목록이 두 벌이 되면 반드시 어긋난다 — 한쪽에서
# '상주형이라 정상'으로 빼 둔 코드를 다른 쪽이 매일 실패로 울리는 식으로.
# 단일 출처는 여기다.

# 우리 작업만 본다. loki_project\cmslab_rival 쪽 CmsLab_*/CMSLab_* 는 남의 것이다.
$OY_TASK_RE = '^(OY_|CP_|Naver_)'

# 그 자체로 정상인 결과 코드. 작업을 가리지 않는다.
#   0        성공
#   267009   실행 중 (0x00041301)
$OY_OK_CODES = @(0, 267009)

# '이 작업에서만' 눈감아 줄 코드.
#
# ⚠️ 코드만 보고 거르면 안 된다. 0xFFFD0000 은 상주형이 10분마다 자신을 다시
#    띄우면서 남기는 값인데, 이걸 전역으로 빼 두면 **같은 코드가 수집 작업에서
#    나와도 조용해진다.** 마찬가지로 OY_Sentinel 을 통째로 빼면 '점검이 걸려서
#    1' 과 '아예 못 떠서 2147942402' 가 구별되지 않는다. 그래서 작업 이름마다
#    눈감아 줄 코드를 못 박는다. 여기 적히지 않은 코드는 전부 실패다.
#
#   OY_SlackBot  4294770688(0xFFFD0000) — 상주형 재시작. 늘 나온다.
#   OY_Sentinel  1 — 점검이 하나라도 걸리면 1 로 끝난다. 그 자체로 이미 슬랙에 보낸다.
#   OY_TaskGuard 1 — 실패를 찾으면 1 로 끝나므로 다음 run 이 자기를 실패로 읽는다.
#                    자기 꼬리를 무는 보고는 아무도 안 보게 만든다.
#
# 신호등(OY_TrafficLight)은 여기 넣지 않는다 — 판정을 마치고 전송까지 됐으면
# 빨강이어도 0 으로 끝내게 만들어 뒀다. 비0 이면 신호등 자신이 깨진 것이고
# 그건 울려야 한다 (2=판정 불가, 3=전송 실패).
$OY_EXPECTED_CODES = @{
    'OY_SlackBot'  = @(4294770688)
    'OY_Sentinel'  = @(1)
    'OY_TaskGuard' = @(1)
}

function Get-OyTaskStatus {
    <#
    등록된 우리 작업의 마지막 실행 결과.

    Class
      ok        정상(0) 또는 실행 중(267009)
      expected  그 작업에서만 눈감아 주기로 한 코드 ($OY_EXPECTED_CODES)
      never     267011 — 한 번도 실행된 적 없음
      killed    267014 — 강제 종료됨
      disabled  작업이 꺼져 있다 (결과 코드와 무관)
      failed    그 외 전부

    -Tasks 로 이미 읽어 둔 목록을 넘기면 다시 열거하지 않는다.
    같은 스크립트 안에서 두 번 열거하면 두 스냅샷이 어긋난다 — 실제로
    task_guard 에서 둘째 열거만 실패하면 첫 열거가 본 실패가 통째로 사라졌다.

    열거 실패는 숨기지 않고 던진다. '작업이 하나도 없다' 와 '못 읽었다' 를
    같은 빈 목록으로 돌려주면 둘 다 초록이 된다.
    #>
    param([object[]]$Tasks)

    if (-not $PSBoundParameters.ContainsKey('Tasks')) {
        $Tasks = @(Get-ScheduledTask -ErrorAction Stop |
                   Where-Object { $_.TaskName -match $OY_TASK_RE -and $_.TaskName -notlike 'CmsLab_*' })
    }

    foreach ($t in $Tasks) {
        $i = $t | Get-ScheduledTaskInfo -ErrorAction Stop
        $code  = [int64]$i.LastTaskResult
        $state = "$($t.State)"
        $okForThis = $OY_EXPECTED_CODES[$t.TaskName]

        if ($state -eq 'Disabled')              { $class = 'disabled' }
        elseif ($OY_OK_CODES -contains $code)   { $class = 'ok' }
        elseif ($okForThis -and ($okForThis -contains $code)) { $class = 'expected' }
        elseif ($code -eq 267011)               { $class = 'never' }
        elseif ($code -eq 267014)               { $class = 'killed' }
        else                                    { $class = 'failed' }

        # 시각으로 뜨는 트리거가 하나라도 있나. 부팅·로그온으로만 뜨는 작업은
        # 기계가 켜져 있는 동안 '다음 실행 예정' 이 원래 비어 있다. 그걸
        # '트리거가 없다' 로 읽으면 그런 작업은 매일 거짓 빨강이 된다.
        $hasTimeTrigger = $false
        foreach ($tr in $t.Triggers) {
            if ("$($tr.CimClass.CimClassName)" -match 'Time|Daily|Weekly|Monthly') {
                $hasTimeTrigger = $true
                break
            }
        }

        $when = if ($i.LastRunTime) { $i.LastRunTime.ToString('MM-dd HH:mm') } else { '-' }
        [PSCustomObject]@{
            Name       = $t.TaskName
            Code       = $code
            State      = $state
            LastRun    = $i.LastRunTime
            NextRun    = $i.NextRunTime
            TimeTrig   = $hasTimeTrigger
            When       = $when
            Class      = $class
            Line       = ("{0,-24} {1}  결과={2}" -f $t.TaskName, $when, $code)
        }
    }
}

function Get-Summary([string[]]$lines) {
    $result = $lines | Where-Object {
        $_ -match '자사 상품|자사 미입점|자사 입점|총\s+\d+|신규\s*\d+|완료 -|스냅샷|기존\s+\d+|경쟁사 시딩'
    } | Where-Object {
        $_ -notmatch '^\s+\(\d+/\d+\)' -and $_ -notmatch 'Top 100 없음'
    } | ForEach-Object {
        $line = $_.Trim()
        # 자사 순위 상세 줄은 앞부분만 (80자 초과 시 잘라냄)
        if ($line.Length -gt 80) { $line = $line.Substring(0, 77) + "..." }
        "  " + $line
    } | Select-Object -First 6
    return ($result -join "`n")
}

# 파수꾼 — 수집기가 exit 0으로 끝나도 결과 데이터가 비었는지 확인한다.
# 올영픽이 2026-08~09 두 달간 "성공적으로 0건 수집"하며 조용히 죽었던 사례 때문.
function Invoke-Sentinel([string]$stage, [string]$logFile) {
    if (-not $stage) { return }
    Push-Location $REPO
    try {
        $out = & $PYTHON -m collector.sentinel $stage --quiet
        "[SENTINEL:$stage]" | Out-File -Append -Encoding UTF8 $logFile
        $out | Out-File -Append -Encoding UTF8 $logFile
    } catch {
        "[SENTINEL:$stage] 점검 실패: $_" | Out-File -Append -Encoding UTF8 $logFile
    } finally {
        Pop-Location
    }
}

# 같은 사이트를 두 수집기가 동시에 때리면 429·403 을 부른다. 한 번에 하나만 돌게 묶는다.
#
# 왜 필요한가: 2026-12-10, 사옥 이사로 꺼져 있던 기계가 13:33 에 켜지자 밀린 작업
# 20여 개가 한꺼번에 떴다. 절반이 0x800710E0(동시 실행 거절)로 튕겼고, 쿠팡 순위는
# 연달아 두 번 돌다 전 카테고리 수집 실패(exit 7, 봇 차단)로 끝났다.
# 스케줄을 아무리 벌려 놔도 '밀린 작업 한꺼번에 실행'앞에서는 소용이 없다.
# 그래서 시각이 아니라 자물쇠로 막는다.
#
# 프로세스가 죽어도 .NET 이 뮤텍스를 풀어 준다(AbandonedMutexException). 그 경우도
# 소유권은 넘어오므로 그대로 진행한다 — 앞 수집기가 죽은 것이지 우리 잘못이 아니다.
function Enter-SiteLock([string]$site, [int]$waitMin) {
    $m = New-Object System.Threading.Mutex($false, "Global\OY_site_$site")
    try {
        if ($m.WaitOne([TimeSpan]::FromMinutes($waitMin))) { return $m }
    } catch [System.Threading.AbandonedMutexException] {
        Write-Host "[LOCK] $site — 앞 수집기가 비정상 종료했다. 자물쇠를 넘겨받는다."
        return $m
    }
    $m.Dispose()
    return $null
}

# 사이트 자물쇠에서 뺀 수집기(-site "")는 '자기 자신'끼리도 안 막혔다.
# 2026-12-11 07:10 에 OY_RankCollector 와 OY_Review_Retry 안의 순위 수집이 1초 차로
# 같이 떠서, 같은 07시 스냅샷을 두 번 저장하고 한쪽은 403 까지 맞았다.
# 사이트 자물쇠로 되돌리면 90분짜리 가격 수집기에 막혀 시간대를 통째로 잃는
# 원래 문제가 돌아온다. 그래서 모듈 단위로 따로 건다.
#
# 같은 모듈이 이미 돌고 있다면 기다려도 어차피 같은 일을 한다. 잠깐만 기다리고
# 건너뛴다 — 그 시각 수집은 먼저 뜬 쪽이 이미 하고 있으므로 잃는 게 없다.
# 자물쇠 순서는 항상 모듈 -> 사이트 다. 반대로 잡는 곳이 없어야 교착이 없다.
function Enter-ModuleLock([string]$module, [int]$waitSec) {
    $m = New-Object System.Threading.Mutex($false, "Global\OY_mod_$($module.Replace('.','_'))")
    try {
        if ($m.WaitOne([TimeSpan]::FromSeconds($waitSec))) { return $m }
    } catch [System.Threading.AbandonedMutexException] {
        Write-Host "[LOCK] $module — 앞 실행이 비정상 종료했다. 자물쇠를 넘겨받는다."
        return $m
    }
    $m.Dispose()
    return $null
}

function Invoke-Collector([string]$module, [string]$label, [int]$timeoutMin = 20, [string]$extraArgs = "", [string]$sentinelStage = "", [string]$site = "oliveyoung", [int]$lockWaitMin = 0) {
    if (-not (Test-Path $LOG_DIR)) { New-Item -ItemType Directory -Path $LOG_DIR | Out-Null }

    # 기다릴 시간을 안 주면 자기 제한시간만큼 기다린다. 그보다 더 기다려 봐야
    # 어차피 자기 차례에 시간이 모자란다.
    if ($lockWaitMin -le 0) { $lockWaitMin = $timeoutMin }

    # 같은 모듈이 이미 돌고 있으면 비킨다. -site "" 로 사이트 자물쇠에서 뺀
    # 수집기도 이건 지난다.
    $modLock = Enter-ModuleLock $module 30
    if (-not $modLock) {
        $skipMsg = "[SKIP] $label — 같은 수집기가 이미 돌고 있다. 이번 차례는 건너뛴다."
        Write-Host $skipMsg
        $dateStr = Get-Date -Format "yyyyMMdd"
        $f = "$LOG_DIR\$($module.Replace('.','_'))_${dateStr}.log"
        "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $skipMsg" | Out-File -Append -Encoding UTF8 $f
        return
    }

    $lock = $null
    try {
        if ($site) {
            $lock = Enter-SiteLock $site $lockWaitMin
            if (-not $lock) {
                $skipMsg = "[SKIP] $label — '$site' 를 다른 수집기가 ${lockWaitMin}분 넘게 쓰고 있다. 이번 차례는 건너뛴다."
                Write-Host $skipMsg
                $dateStr = Get-Date -Format "yyyyMMdd"
                $f = "$LOG_DIR\$($module.Replace('.','_'))_${dateStr}.log"
                "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $skipMsg" | Out-File -Append -Encoding UTF8 $f
                # 실패가 아니다. 다음 차례에 정상으로 돈다. OY_FAILED 를 올리지 않는다.
                return
            }
        }
        try {
            Invoke-CollectorInner $module $label $timeoutMin $extraArgs $sentinelStage
        } finally {
            if ($lock) { $lock.ReleaseMutex(); $lock.Dispose() }
        }
    } finally {
        $modLock.ReleaseMutex(); $modLock.Dispose()
    }
}

function Invoke-CollectorInner([string]$module, [string]$label, [int]$timeoutMin = 20, [string]$extraArgs = "", [string]$sentinelStage = "") {

    $dateStr = Get-Date -Format "yyyyMMdd"
    $logFile = "$LOG_DIR\$($module.Replace('.','_'))_${dateStr}.log"
    $stamp   = Get-Date -Format "yyyy-MM-dd HH:mm:ss"

    "[$stamp] ===== START: $label =====" | Out-File -Append -Encoding UTF8 $logFile

    # 임시 파일 이름이 고정이면 동시에 도는 수집기들이 같은 파일을 쓰고 서로 지운다.
    # 02:10 의 Rank 가 02:00 의 Price 와 겹쳐 로그가 섞이고 "다른 프로세스가 사용 중"
    # 오류가 실제로 났다. 모듈명과 PID 로 분리한다.
    $slug   = $module.Replace('.', '_')
    $stdout = "$LOG_DIR\_stdout_${slug}_$PID.tmp"
    $stderr = "$LOG_DIR\_stderr_${slug}_$PID.tmp"

    # 리다이렉트된 출력은 블록 버퍼링이라, 시간 초과로 taskkill 하면 버퍼에 있던
    # 진행 상황이 통째로 날아간다. 경쟁사 수집기가 12-05 와 12-10 에 60분을 돌고
    # 죽었는데 로그에는 START 와 TIMEOUT 두 줄뿐이라 어디서 느린지 알 수 없었다.
    # -u 를 주면 바로바로 파일에 떨어진다.
    $argList = "-u -m $module"
    if ($extraArgs) { $argList = "$argList $extraArgs" }
    $proc = Start-Process -FilePath $PYTHON `
        -ArgumentList $argList `
        -WorkingDirectory $REPO `
        -RedirectStandardOutput $stdout `
        -RedirectStandardError  $stderr `
        -NoNewWindow -PassThru

    # .NET 은 Handle 을 한 번 잡아 둬야 종료 후에도 ExitCode 를 돌려준다.
    $null = $proc.Handle

    # -Wait 는 무기한 대기라 timeoutMin 이 그동안 죽은 인자였다. 멈춘 수집기를
    # 끊지 못해 작업 스케줄러 한도로 조용히 사라졌다.
    $timedOut = $false
    if (-not $proc.WaitForExit($timeoutMin * 60 * 1000)) {
        $timedOut = $true
        "[TIMEOUT] ${timeoutMin}분 초과 — 프로세스 트리를 종료한다" |
            Out-File -Append -Encoding UTF8 $logFile
        & taskkill.exe /PID $proc.Id /T /F 2>&1 | Out-Null
        $proc.WaitForExit(10000) | Out-Null
    }

    $outLines = @()
    if (Test-Path $stdout) {
        $outLines = Get-Content $stdout -Encoding UTF8
        $outLines | Out-File -Append -Encoding UTF8 $logFile
        Remove-Item $stdout -Force
    }
    if (Test-Path $stderr) {
        $errText = (Get-Content $stderr -Encoding UTF8 -Raw)
        if ($errText -and $errText.Trim()) {
            "[STDERR]" | Out-File -Append -Encoding UTF8 $logFile
            $errText   | Out-File -Append -Encoding UTF8 $logFile
        }
        Remove-Item $stderr -Force
    }

    $end  = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $code = $proc.ExitCode
    if ($timedOut) { $code = 124 }   # 강제 종료된 프로세스의 코드는 믿을 수 없다

    if ($code -ne 0) {
        $global:OY_FAILED++
        if ($timedOut) {
            Send-Slack "❌❌❌ [OY] $label 시간 초과❌❌❌`n$end`n${timeoutMin}분을 넘겨 강제 종료했다"
            "[$end] FAILED (timeout ${timeoutMin}m)" | Out-File -Append -Encoding UTF8 $logFile
            return
        }
        "[$end] FAILED (exit=$code)" | Out-File -Append -Encoding UTF8 $logFile
        $logLines = Get-Content $logFile -Encoding UTF8
        # 파수꾼은 '어느 점검이' 깨졌는지가 전부다. 실패 항목을 그대로 보낸다.
        # 이게 없으면 슬랙에는 'FAILED (exit=1)'만 가고 로그를 열어야 알 수 있다.
        $failed = $logLines | Where-Object { $_ -match '^\s*❌' } | Select-Object -First 5
        if ($failed) {
            $errLine = ($failed | ForEach-Object { $_.Trim() }) -join "`n"
        } else {
            $errLine = $logLines |
                Where-Object { $_ -match 'Error:|Exception:|FAILED' -and $_ -notmatch '^\s+File ' } |
                Select-Object -Last 1
        }
        Send-Slack "❌❌❌ [OY] $label 실패❌❌❌`n$end`n$errLine"
    } else {
        "[$end] OK" | Out-File -Append -Encoding UTF8 $logFile
        $summary = Get-Summary $outLines
        Send-Slack "[OY] OK  $label 완료 | $end`n$('=' * 20)`n$summary"

        # exit 0이어도 데이터가 비었을 수 있다 — 파수꾼이 결과를 검증하고 이상 시 자체 알림
        Invoke-Sentinel $sentinelStage $logFile
    }

    # *.log 만 지우고 있어서 .transcript 5,200여 개와 .txt 600여 개가 한 번도
    # 정리되지 않았다. 대부분은 800바이트짜리 빈 껍데기다.
    # 삭제 실패(사용 중 등)로 수집기 전체가 죽지 않도록 오류는 무시한다.
    # 경로 끝에 \* 가 없으면 -Include 는 아무것도 못 잡는다(조용히 0건).
    Get-ChildItem "$LOG_DIR\*" -Include "*.log", "*.txt", "*.transcript" -File -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-30) } |
        Remove-Item -Force -ErrorAction SilentlyContinue

    # 비정상 종료로 남은 임시 파일 (하루 지난 것만)
    Get-ChildItem $LOG_DIR -Filter "_std*.tmp" -File -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-1) } |
        Remove-Item -Force -ErrorAction SilentlyContinue
}
