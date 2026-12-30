#requires -Version 5.1
<#
작업 스케줄러 파수꾼 — 두 가지를 한다.

  1) 경로 교정
     등록된 작업이 가리키는 저장소 경로를 '지금 이 저장소' 로 맞춘다.
     2026-12-01 에 저장소를 옮기면서 작업 경로만 고치고 스크립트 안의
     경로는 그대로 둬서 수집기 전부가 7시간 죽었다. 스크립트 쪽은
     $PSScriptRoot 로 바꿔 더 이상 안 깨지지만, 작업 스케줄러에 박힌
     경로 25개는 여전히 손으로 고쳐야 한다. 그걸 여기서 한다.

  2) 상태 감시
     각 작업의 마지막 실행 결과를 읽어 실패를 슬랙으로 알린다.
     2026-12-02 에 CP_* 8개가 전부 결과 1 이었는데 아무도 몰랐다.
     파수꾼(collector.sentinel)은 DB 에 데이터가 들어왔는지를 보지,
     작업이 성공했는지는 안 본다. 그리고 그 파수꾼마저 같은 경로
     문제로 죽어 있었다 — 감시자가 감시 대상과 같은 줄에 묶여 있었다.
     이 스크립트는 DB 도 파이썬도 쓰지 않는다. 그 줄에서 떨어뜨렸다.

쓰는 법
     .\task_guard.ps1              # 뭘 고칠지 보여만 준다
     .\task_guard.ps1 -Apply       # 실제로 고치고, 실패가 있으면 슬랙으로 알린다
     .\task_guard.ps1 -Apply -Quiet  # 조용히 (작업 스케줄러용)
#>
[CmdletBinding()]
param(
    [switch]$Apply,
    [switch]$Quiet
)

$ErrorActionPreference = 'Stop'
$REPO = Split-Path $PSScriptRoot -Parent
. "$REPO\scripts\_common.ps1"

# 어떤 작업을 보고 어떤 결과 코드를 실패로 칠지는 _common.ps1 이 정한다
# ($OY_TASK_RE / Get-OyTaskStatus). 신호등도 같은 걸 읽는다 — 목록을 여기
# 따로 두면 둘이 어긋난 채로 몇 달 간다.
$OURS = $OY_TASK_RE

# 저장소 폴더 이름. 작업에 박힌 경로에서 이 이름까지를 저장소 뿌리로 본다.
$REPO_LEAF = Split-Path $REPO -Leaf
$PATH_RE = "(?i)[A-Za-z]:\\[^""'<>|\r\n]*?$([regex]::Escape($REPO_LEAF))"

function Write-Line([string]$t, [string]$color = 'Gray') {
    if (-not $Quiet) { Write-Host $t -ForegroundColor $color }
}

Write-Line "=== 작업 스케줄러 파수꾼 ===" 'Cyan'
Write-Line "저장소: $REPO"
Write-Line "시각:   $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') KST`n"

$tasks = @(Get-ScheduledTask -ErrorAction SilentlyContinue |
           Where-Object { $_.TaskName -match $OURS -and $_.TaskName -notlike 'CmsLab_*' })
if (-not $tasks) {
    Write-Line "우리 작업을 하나도 못 찾았다. 이름 규칙이 바뀌었나?" 'Red'
    exit 1
}

# ── 1) 경로 교정 ────────────────────────────────────────
$fixed    = @()
$broken   = @()
foreach ($t in $tasks) {
    $newActions = @()
    $dirty = $false

    foreach ($a in $t.Actions) {
        $ex = $a.Execute
        $ar = $a.Arguments
        $wd = $a.WorkingDirectory

        foreach ($f in 'ex', 'ar', 'wd') {
            $v = (Get-Variable $f -ValueOnly)
            if ($v -and $v -match $PATH_RE) {
                # $REPO 는 경로라 '$' 가 없다. 그래서 치환 문자열로 그대로 써도 된다.
                $nv = $v -replace $PATH_RE, $REPO
                if ($nv -ne $v) {
                    Set-Variable $f -Value $nv
                    $dirty = $true
                }
            }
        }

        # 가리키는 파일이 실제로 있는지도 본다. 경로를 고쳤는데도 없으면
        # 스크립트가 사라졌거나 이름이 바뀐 것이다 — 조용히 두면 안 된다.
        $m = [regex]::Match("$ex $ar", $PATH_RE + "[^""'<>|\r\n]*")
        if ($m.Success -and -not (Test-Path $m.Value)) {
            $broken += "$($t.TaskName) → $($m.Value)"
        }

        $p = @{ Execute = $ex }
        if ($ar) { $p.Argument = $ar }
        if ($wd) { $p.WorkingDirectory = $wd }
        $newActions += (New-ScheduledTaskAction @p)
    }

    if ($dirty) {
        $fixed += $t.TaskName
        if ($Apply) {
            Set-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath -Action $newActions | Out-Null
        }
    }
}

if ($fixed) {
    $verb = if ($Apply) { '고침' } else { '고쳐야 함(-Apply 를 줘라)' }
    Write-Line "① 경로 $verb — $($fixed.Count)개" 'Yellow'
    $fixed | ForEach-Object { Write-Line "   $_" }
} else {
    Write-Line "① 경로 — 전부 이 저장소를 가리킨다 ($($tasks.Count)개)" 'Green'
}
if ($broken) {
    Write-Line "`n!! 가리키는 파일이 없는 작업 $($broken.Count)개" 'Red'
    $broken | ForEach-Object { Write-Line "   $_" 'Red' }
}

# ── 2) 상태 감시 ────────────────────────────────────────
# ① 에서 이미 읽어 둔 $tasks 를 그대로 넘긴다. 여기서 다시 열거하면 스냅샷이
# 두 벌이 되고, 둘째 열거만 실패했을 때 첫 열거가 본 실패가 통째로 사라진다
# (실패 1건·exit 1 이어야 할 run 이 실패 없음·exit 0 으로 끝났다).
$status = @(Get-OyTaskStatus -Tasks $tasks)

# 실패로 알리는 것은 '비정상 종료' 뿐이다. 그 작업에서만 눈감아 주기로 한
# 코드(상주형 재시작, 자체 보고 1)는 참고로만 적는다.
# 못 읽은 작업(unknown)도 실패 쪽에 넣는다. 모르는 것을 조용히 두면 그 작업은
# 영영 안 보인다.
$failed = @($status | Where-Object { $_.Class -in 'failed', 'unknown' } | ForEach-Object { $_.Line })
$noisy  = @($status | Where-Object { $_.Class -eq 'expected' } | ForEach-Object { $_.Line })

Write-Line ""
if ($failed) {
    Write-Line "② 마지막 실행이 실패한 작업 $($failed.Count)개" 'Red'
    $failed | ForEach-Object { Write-Line "   $_" 'Red' }
} else {
    Write-Line "② 마지막 실행 — 실패 없음" 'Green'
}
if ($noisy -and -not $Quiet) {
    Write-Line "   (참고) 상주형 종료 코드 $($noisy.Count)개 — 실패로 치지 않는다" 'DarkGray'
    $noisy | ForEach-Object { Write-Line "     $_" 'DarkGray' }
}

# ── 3) 다음에 옮겨도 찾을 수 있게 위치를 남긴다 ──────────
# 저장소 밖(ProgramData)의 부트스트랩이 이 값을 먼저 본다.
if ($Apply) {
    try {
        [Environment]::SetEnvironmentVariable('OY_REPO', $REPO, 'Machine')
    } catch {
        Write-Line "   OY_REPO 환경변수를 못 썼다: $_" 'Yellow'
    }
    $bootDir = Join-Path $env:ProgramData 'oy-taskguard'
    $bootSrc = "$REPO\scripts\taskguard_boot.ps1"
    if (Test-Path $bootSrc) {
        if (-not (Test-Path $bootDir)) { New-Item -ItemType Directory -Path $bootDir -Force | Out-Null }
        Copy-Item $bootSrc (Join-Path $bootDir 'boot.ps1') -Force
    }
}

# ── 알림 ────────────────────────────────────────────────
if ($Apply -and ($failed -or $broken -or $fixed)) {
    $msg = @("[OY] 작업 스케줄러 점검 — $(Get-Date -Format 'yyyy-MM-dd HH:mm')")
    if ($fixed)  { $msg += "경로를 이 저장소로 고침 $($fixed.Count)개: $($fixed -join ', ')" }
    if ($broken) { $msg += "가리키는 파일이 없음 $($broken.Count)개:`n" + ($broken -join "`n") }
    if ($failed) { $msg += "마지막 실행 실패 $($failed.Count)개:`n" + ($failed -join "`n") }
    Send-Slack ($msg -join "`n")
}

# 찾아서 알린 것은 '자체 보고' 다. 10 으로 끝내야 다음 run 이 이걸 고장으로
# 읽지 않는다. 1 은 남겨 둔다 — 이 스크립트가 처리 못 한 오류로 죽으면
# powershell 이 1 을 돌려주고, 그건 실패로 보여야 한다 (_common.ps1 참고).
if ($failed -or $broken) { exit $OY_SELF_REPORT_CODE }
exit 0
