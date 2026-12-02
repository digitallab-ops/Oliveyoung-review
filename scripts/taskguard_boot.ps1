#requires -Version 5.1
<#
저장소 밖에 두는 부트스트랩. 작업 스케줄러는 이 파일만 가리킨다.

왜 저장소 밖인가:
    저장소가 옮겨지면 저장소 안을 가리키던 작업은 전부 못 찾는다.
    경로를 고쳐 주는 task_guard.ps1 자신도 저장소 안에 있으니 같이 사라진다.
    닭과 달걀이다. 그래서 '저장소를 찾는 일' 만 하는 이 작은 파일을
    C:\ProgramData\oy-taskguard\boot.ps1 로 복사해 두고, 작업은 그쪽을 부른다.
    이 파일은 저장소가 어디로 가든 제자리에 있다.

찾는 순서:
    1. OY_REPO 환경변수 (task_guard.ps1 -Apply 가 매번 갱신한다)
    2. 흔한 자리 몇 곳
    3. 고정 드라이브를 3단계까지만 훑기 (전체 검색은 안 한다)
#>
[CmdletBinding()]
param([switch]$Quiet)

$LEAF   = 'Ollive0-CellFusionC-Review'
$MARKER = 'scripts\task_guard.ps1'

function Test-Repo([string]$p) {
    return ($p -and (Test-Path (Join-Path $p $MARKER)))
}

$repo = $null

# 1) 환경변수
if (Test-Repo $env:OY_REPO) { $repo = $env:OY_REPO }
if (-not $repo) {
    $m = [Environment]::GetEnvironmentVariable('OY_REPO', 'Machine')
    if (Test-Repo $m) { $repo = $m }
}

# 2) 흔한 자리
if (-not $repo) {
    foreach ($c in @(
        "C:\loki_project\oliveyounginsight\$LEAF",
        "C:\oliveyounginsight\$LEAF",
        "C:\$LEAF",
        "D:\loki_project\oliveyounginsight\$LEAF"
    )) {
        if (Test-Repo $c) { $repo = $c; break }
    }
}

# 3) 고정 드라이브를 얕게 훑기
if (-not $repo) {
    foreach ($d in (Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3' |
                    Select-Object -ExpandProperty DeviceID)) {
        $hit = Get-ChildItem "$d\" -Directory -Depth 3 -Filter $LEAF -ErrorAction SilentlyContinue |
               Where-Object { Test-Repo $_.FullName } |
               Select-Object -First 1
        if ($hit) { $repo = $hit.FullName; break }
    }
}

if (-not $repo) {
    Write-Host "저장소를 못 찾았다. $LEAF 를 어디로 옮겼는지 확인하고" -ForegroundColor Red
    Write-Host "OY_REPO 환경변수를 그 경로로 맞춰라." -ForegroundColor Red
    exit 2
}

if (-not $Quiet) { Write-Host "저장소: $repo" }
& "$repo\$MARKER" -Apply -Quiet:$Quiet
exit $LASTEXITCODE
