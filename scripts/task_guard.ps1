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

# 우리 작업만 본다. loki_project\cmslab_rival 쪽 CmsLab_*/CMSLab_* 는 남의 것이다.
$OURS = '^(OY_|CP_|Naver_)'

# 저장소 폴더 이름. 작업에 박힌 경로에서 이 이름까지를 저장소 뿌리로 본다.
$REPO_LEAF = Split-Path $REPO -Leaf
$PATH_RE = "(?i)[A-Za-z]:\\[^""'<>|\r\n]*?$([regex]::Escape($REPO_LEAF))"

# 실패로 치지 않는 결과 코드.
#   0        성공
#   267009   실행 중            (0x00041301)
#   267011   아직 실행된 적 없음 (0x00041303)
#   267014   사용자가 종료함     (0x00041306)
#   4294770688 (0xFFFD0000) 는 상주형(OY_SlackBot 등)에서 늘 나온다.
#              이걸 실패로 치면 매번 울려서 아무도 안 본다. 따로 적어만 둔다.
$OK_CODES     = @(0, 267009, 267011, 267014)
$NOISY_CODES  = @(4294770688)

# 비0 이 '고장' 이 아니라 '점검 결과를 알렸다' 는 뜻인 작업들.
#   OY_Sentinel  — 점검이 하나라도 걸리면 1 로 끝난다. 그 자체로 이미 슬랙에 보낸다.
#   OY_TaskGuard — 이 스크립트다. 실패를 찾으면 1 로 끝나므로 다음 run 이 자기를
#                  실패로 읽는다. 자기 꼬리를 무는 보고는 아무도 안 보게 만든다.
# 둘 다 '참고' 로만 적고 알림에는 넣지 않는다.
$SELF_REPORTING = @('OY_Sentinel', 'OY_TaskGuard')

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
$failed = @()
$noisy  = @()
foreach ($t in $tasks) {
    $i = $t | Get-ScheduledTaskInfo
    $code = [int64]$i.LastTaskResult
    if ($OK_CODES -contains $code) { continue }
    $when = if ($i.LastRunTime) { $i.LastRunTime.ToString('MM-dd HH:mm') } else { '-' }
    $line = "{0,-24} {1}  결과={2}" -f $t.TaskName, $when, $code
    if ($NOISY_CODES -contains $code -or $SELF_REPORTING -contains $t.TaskName) { $noisy += $line }
    else { $failed += $line }
}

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

if ($failed -or $broken) { exit 1 }
exit 0
