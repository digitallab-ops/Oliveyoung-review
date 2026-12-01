# AWS RDS 이관 일정 알림 (sales_dashboard / rival_intel / market_monitor 3종 전부).
#
# 왜 있는가:
#   market 컷오버가 2026-12-19(토) 한 번뿐이고, 그 앞에 sales(11/25)·rival(11/28)
#   컷오버와 롤백 판단 기한이 줄줄이 있다. 날짜를 놓치면 되돌릴 데가 없다.
#   사람 기억에 맡기지 않는다.
#
#   작업 스케줄러 OY_MigrationReminder 가 매일 09:00 / 17:00 / 20:00 에 부른다.
#   오늘·이 시각에 해당하는 항목이 있을 때만 슬랙을 보낸다. 없으면 조용히 끝난다.
#   보낸 항목은 logs\migration_reminder.sent 에 적어 두 번 보내지 않는다.
#
#   [우리] 로 시작하는 줄이 사장님이 직접 해야 하는 것이다.
#   sales / rival 은 다른 프로젝트라 알림만 한다 — 이 스크립트는 그쪽을 건드리지 않는다.
#
#   일정이 바뀌면 아래 $PLAN 만 고친다. docs\migration_checklist.md 와 같이 본다.

# 저장소 위치를 박아 두면 옮기는 순간 전부 죽는다. 2026-12-01 에 그랬다 —
# 저장소만 옮기고 이 줄이 남아 09:22 이후 수집기가 _common.ps1 을 못 찾아
# 즉사했는데, 작업 스케줄러에는 로그만 쌓였다. 제 위치에서 구한다.
$REPO = Split-Path $PSScriptRoot -Parent
. "$REPO\scripts\_common.ps1"

$SENT = "$LOG_DIR\migration_reminder.sent"

# Date = yyyy-MM-dd, Hour = 0~23 (그 시각 트리거에서만, ±1시간 허용)
$PLAN = @(
  @{ Date="2026-11-19"; Hour=9;  Title="위시켓 회신 마감 · 오늘 21:00 sales 시험 dump";
     Body=@("오늘 21:00 위시켓이 sales 시험 dump·복원을 한다. [우리] 그 시간 sales 업로드 금지.",
            "[우리] 아직 회신 안 했으면 오늘 보낸다 — 요구할 것은 docs\migration_checklist.md.",
            "[우리] ★ 회사 AWS 계정 있는지 확인. 없으면 12/19 컷오버가 통째로 막힌다.") }

  @{ Date="2026-11-20"; Hour=9;  Title="★ 새 사옥 회선 개통일 · sales 시험 결과 · 앱 접속 계정";
     Body=@("[우리] ★ 오늘 새 사옥 회선 개통 — 고정 IP 를 받아서 위시켓에 전달한다.",
            "       '현 사옥 125.143.163.67 과 함께 둘 다 열어달라' 고 요청할 것.",
            "       그래야 12/9 이사 전후로 안 끊기고 12/19 에도 IP 로 막히지 않는다.",
            "오늘 위시켓이 시험 복원 결과와 앱 접속 계정을 메일로 준다.",
            "[우리] 테이블 11개 행 수, item_raw_id_seq 값(2,139,989 근처) 확인.",
            "[우리] 앱 계정이 '스키마 소유자' 인지, public 에 동명 테이블이 없다는 답이 왔는지.",
            "[우리] 시험 복원본에 붙여본다 — 운영 앱 말고 임시/로컬로 기동, 로그인, 업로드 쓰기 1회.",
            "       market 때 받을 계정도 같은 형태다. OWNER 가 빠져 있으면 지금 짚는다.") }

  @{ Date="2026-11-24"; Hour=9;  Title="내일 sales 컷오버 (21:00~22:00)";
     Body=@("[우리] 내일 21:00 에 sales 앱을 정지해야 한다. 미리 정지 방법 확인.",
            "[우리] 내일 rival 풀스캔은 하루 미룬다 — 오늘 안에 조정.") }

  @{ Date="2026-11-25"; Hour=20; Title="★ 1시간 뒤 sales 컷오버 (21:00~22:00)";
     Body=@("[우리] (1) 21:00 Render 앱 정지 — 업로드가 진행 중이 아닌지 먼저 확인",
            "[우리] (2) 슬랙에 「앱 정지 완료」",
            "[우리] (3) ★ 위시켓 복원·대사 완료 알림을 기다린다 — 완료 전엔 주소를 바꾸지 마라",
            "[우리] (4) DATABASE_URL 교체 → 재배포",
            "[우리] (5) 앱 기동·로그인·업로드 쓰기 1회, 행 수·시퀀스 10개 대사",
            "[우리] rival 풀스캔 하루 미뤘는지 확인. 롤백 판단 기한은 11/28 22:00.",
            "※ 올리브영 수집기 23개는 그대로 둔다 — sales 는 다른 DB다.") }

  @{ Date="2026-11-27"; Hour=9;  Title="내일 rival 컷오버 (12:00~16:30)";
     Body=@("[우리] 내일 12:00 전에 rival 스케줄러를 정지해야 한다.",
            "[우리] 내일 22:00 이 sales 롤백 판단 기한이다 — 오늘까지 sales 상태 확인해 둔다.") }

  @{ Date="2026-11-28"; Hour=9;  Title="★ 오늘 rival 컷오버 12:00~16:30 · sales 롤백 판단 22:00";
     Body=@("[우리] (1) 12:00 전 rival 수집 스케줄러 정지 (CmsLab_RivalMonitor / CMSLab_RivalScheduler) → 슬랙",
            "      ※ 올리브영 수집기 23개는 그대로 둔다 — rival 은 다른 DB다.",
            "[우리] (2) 위시켓 복원·대사 완료를 기다린다",
            "[우리] (3) 환경변수 교체: 사내 Windows 수집기 + Render 웹(조회·MCP·Slack 봇) → 재시작",
            "[우리] (4) 스케줄러 말고 수동으로 수집 1회 돌려 쓰기 검증",
            "[우리] (5) 34개 테이블 행 수, 시퀀스 26개, 대시보드·봇 정상 확인",
            "[우리] (6) 스케줄러 재개 — 앞 메일엔 11/29 05:30. rival 담당과 정한다.",
            "[우리] sales 롤백 판단 기한 오늘 22:00 — 넘기면 못 되돌린다.") }

  @{ Date="2026-11-28"; Hour=20; Title="★ sales 롤백 판단 2시간 전 (22:00)";
     Body=@("[우리] sales 이상 있으면 지금 결정한다. 22:00 넘기면 끝이다.",
            "rival 복원 결과도 확인.") }

  @{ Date="2026-12-01"; Hour=9;  Title="★ 오늘 16:30 rival 롤백 판단 기한";
     Body=@("[우리] rival 정상인지 확인하고 16:30 전에 판단한다.",
            "[우리] market 숙제 점검: AWS 계정 / EC2 + 탄력적 IP(EIP) 진행 상황.") }

  @{ Date="2026-12-02"; Hour=9;  Title="D-17 · 호스팅 이전 마지노선";
     Body=@("[우리] EC2 + EIP 아직이면 지금부터 해야 12/12 에 끝난다.",
            "Vercel Hobby 는 고정 송신 IP 가 없어 컷오버 순간 대시보드가 죽는다.",
            "t4g.small 퍼블릭 서브넷 + EIP = 약 $19/월 (NAT 불필요).") }

  @{ Date="2026-12-04"; Hour=9;  Title="다음주 사옥 이사 (12/6~9) · 이 PC 는 12/7 이동";
     Body=@("[우리] 1) 새 사옥 IP 가 보안그룹에 열려 있는지 확인 (11/20 에 전달한 것).",
            "        막혀 있으면 오늘 요청해야 이사 전에 반영된다.",
            "[우리] 2) 12/12~13 시험 복원이 이사 직후다 — 그 전에 이 PC 가 돌아와 있어야 한다.",
            "[우리] 3) 12/7 절차는 그날 아침에 다시 보낸다. 끄기 전 cutover_stop.ps1 을 돌리면 된다.") }

  @{ Date="2026-12-07"; Hour=9;  Title="★ 오늘 이 워크스테이션 이사 — 끄기 전/켠 뒤 절차";
     Body=@("IP 나 수집기 설정은 바꿀 게 없다. 전부 나가는 연결이라 IP 와 무관하다.",
            "문제는 재부팅이다. OY_ 13개는 '놓친 실행 즉시 실행' 이라 켜면 한꺼번에 돈다.",
            "",
            "[우리] 끄기 전:",
            "  1) .\\scripts\\cutover_stop.ps1  — 수집기 23개 정지 + 밀린 실행 폭주 방지",
            "  2) 돌고 있는 수집이 없는지 확인하고 종료",
            "",
            "[우리] 새 사옥에서 켠 뒤:",
            "  1) (Invoke-WebRequest ifconfig.me/ip -UseBasicParsing).Content",
            "     → 11/20 에 위시켓에 전달한 IP 와 같은지 확인",
            "  2) Test-NetConnection cmslab-prod-peopleit.cdm20imswgki.ap-northeast-2.rds.amazonaws.com -Port 5432",
            "  3) 슬랙 봇이 살아났는지 확인 (bot.py 프로세스가 보이면 된다)",
            "  4) .\\scripts\\cutover_resume.ps1 -Move  — 수집기 23개 재개 + 스풀 반영",
            "     (-Move 는 'DB 는 그대로, PC 만 껐다 켬' 이라는 뜻이다)") }

  @{ Date="2026-12-10"; Hour=9;  Title="이사 후 접속 확인";
     Body=@("[우리] 새 IP 에서 RDS 5432 가 열렸는지 확인:",
            "  Test-NetConnection cmslab-prod-peopleit.cdm20imswgki.ap-northeast-2.rds.amazonaws.com -Port 5432",
            "막혀 있으면 위시켓에 새 IP 반영 요청.",
            "[우리] 이사가 끝났으면 옛 IP 125.143.163.67 제거를 요청한다.") }

  @{ Date="2026-12-11"; Hour=9;  Title="내일·모레 market 시험 복원 예정";
     Body=@("12/12~13 에 market 시험 복원 — 아직 미확정이면 오늘 위시켓에 확답받는다.",
            "1,065MB / market_rankings 327만 행. 리허설 없이 12/19 로 가면 안 된다.",
            "[우리] 그리고 오늘이 호스팅 이전 마감 전날이다.") }

  @{ Date="2026-12-12"; Hour=9;  Title="★ D-7 · 호스팅 이전 마감 · market 시험 복원";
     Body=@("[우리] 오늘까지 EC2 에서 대시보드가 떠야 한다.",
            "[우리] EIP 를 위시켓에 전달해 보안 그룹에 넣는다 — 당일에 열면 검증할 시간이 없다.") }

  @{ Date="2026-12-14"; Hour=9;  Title="market 시험 복원 결과 검증";
     Body=@("[우리] 시험 복원본에 붙어서 확인할 것:",
            " - 스키마 5개 이름 그대로인가 (oliveyoung/coupang/amazon/naver/sephora)",
            " - 앱 계정이 스키마 OWNER 인가 (ALTER TABLE·CREATE INDEX 가 되는가)",
            " - timestamp 샘플이 KST 그대로인가 (변환 금지 합의)",
            " - python scripts\cutover_verify.py compare") }

  @{ Date="2026-12-15"; Hour=9;  Title="sales·rival dump 역할 만료일";
     Body=@("오늘 sales·rival 의 dump 역할이 만료된다 (위시켓 설정).",
            "[우리] market 의 dump_reader 만료는 12/26 — 현재 설정값 확인해 둔다.") }

  @{ Date="2026-12-18"; Hour=9;  Title="★ D-1 · 내일 market 컷오버";
     Body=@("[우리] 오늘 할 것:",
            " - 사전 스냅샷:  python scripts\cutover_verify.py snapshot",
            " - 리허설:      .\scripts\cutover_stop.ps1 -WhatIf",
            "   (-WhatIf 는 끌 목록만 본다. 정지가 되는지는 당일에만 알 수 있다)",
            " - 새 DATABASE_URL 준비 (sslmode=require, 포트 5432)",
            " - 내일 rival 스케줄러도 정지해야 한다 — 방법 확인.") }

  @{ Date="2026-12-19"; Hour=9;  Title="★★ 오늘 market 컷오버 18:00~23:30";
     Body=@("[우리] 순서:",
            " (1) .\scripts\cutover_stop.ps1   ← 수집기 23개 정지 + 스풀 가동",
            "     화면에 '정지 확인: 23/23 꺼짐' 이 떠야 한다. 그보다 작으면 멈추고",
            "     안 꺼진 것을 손으로 끈 뒤 다시 돌려라. 위시켓에 알리는 건 그 다음이다.",
            " (2) rival 스케줄러도 정지",
            " (3) 재검증 엔드포인트 차단 (REVALIDATE_SECRET 비우고 재배포)",
            " (4) python scripts\cutover_verify.py connections  ← 쓰는 세션 0 확인",
            " (5) 이관 슬랙방에 '①~③ 완료' 공지  ← 이걸 남겨야 위시켓이 덤프를 시작한다",
            " (6) 복원·대사 완료를 기다린다 — 완료 전엔 주소를 바꾸지 마라",
            " (7) DATABASE_URL 교체: 대시보드 / 수집기 23개 / MCP 서버 / Slack 봇",
            " (8) python scripts\cutover_verify.py compare  ← 36개 테이블·시퀀스 22개",
            " (9) .\scripts\cutover_resume.ps1  ← 스풀 flush + 수집기 재개",
            "대안 일정 없다. 오늘 끝내야 한다. 롤백 기한 12/22 23:30.") }

  @{ Date="2026-12-19"; Hour=17; Title="★★ market 컷오버 1시간 전";
     Body=@("[우리] 18:00 시작. 지금 .\scripts\cutover_stop.ps1 실행 준비.",
            "멈추는 동안 순위·프로모션은 스풀이 매시 받아 둔다 — 구멍 안 생긴다.") }

  @{ Date="2026-12-20"; Hour=9;  Title="컷오버 다음날 점검";
     Body=@("[우리] 1) 밤사이 수집기가 새 DB 에 정상으로 넣었나 (행 수 증가)",
            "[우리] 2) 대시보드 정상 렌더",
            "[우리] 3) 스풀에 남은 파일 없나:  python -m collector.spool status",
            "롤백 기한 12/22(화) 23:30.") }

  @{ Date="2026-12-22"; Hour=9;  Title="★ 오늘 23:30 market 롤백 판단 기한";
     Body=@("[우리] 이 시각을 넘기면 되돌릴 수 없다.",
            "판단 근거: 수집 성공 / 행 수 증가 / 대시보드 렌더 / 누락 테이블.") }

  @{ Date="2026-12-22"; Hour=20; Title="★ 롤백 기한 3시간 30분 전 (23:30)";
     Body=@("[우리] 되돌릴 거면 지금 결정한다. 23:30 이 마지막이다.") }

  @{ Date="2026-12-26"; Hour=9;  Title="market dump 역할 만료일";
     Body=@("[우리] 오늘 dump_reader 가 만료된다 (우리가 설정한 값).",
            "[우리] 문제 없으면 구 Supabase 보존 기간을 확인하고 정리 계획을 잡는다.",
            "[우리] 이 알림 작업도 이제 지워도 된다:",
            "       Unregister-ScheduledTask -TaskName OY_MigrationReminder -Confirm:`$false") }
)

$today = Get-Date -Format "yyyy-MM-dd"
$hour  = [int](Get-Date -Format "HH")

$sentKeys = @()
if (Test-Path $SENT) { $sentKeys = Get-Content $SENT -Encoding UTF8 }

$fired = 0
foreach ($item in $PLAN) {
    if ($item.Date -ne $today) { continue }
    # 트리거가 밀려 09:05 에 돌아도 받게 ±1시간 허용한다.
    if ([math]::Abs($hour - $item.Hour) -gt 1) { continue }

    $key = "$($item.Date)_$($item.Hour)"
    if ($sentKeys -contains $key) { continue }

    $cut  = [datetime]"2026-12-19"
    $dday = [int]([datetime]$item.Date - $cut).TotalDays
    $mark = if ($dday -lt 0) { "D$dday" } elseif ($dday -eq 0) { "D-DAY" } else { "D+$dday" }

    $text = ":calendar: *[이관] $($item.Title)*  ($mark / market 컷오버 2026-12-19 18:00)`n" +
            ($item.Body -join "`n") +
            "`n`n상세: docs\migration_checklist.md"

    Send-Slack $text
    Write-Host "[$today ${hour}시] 보냄: $($item.Title)"
    Add-Content -Path $SENT -Value $key -Encoding UTF8
    $fired++
}

if ($fired -eq 0) { Write-Host "[$today ${hour}시] 해당 일정 없음" }
exit 0
