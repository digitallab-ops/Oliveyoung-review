# AWS RDS 이관 체크리스트

위시켓 회신(2026-11-18)과 사장님이 준 확정 스케줄·체크리스트 기준. 날짜는 전부 KST.
**알림은 `scripts/migration_reminder.ps1`(작업 스케줄러 `OY_MigrationReminder`)이 09:00/17:00/20:00에 슬랙으로 보낸다.**
일정이 바뀌면 그 파일의 `$PLAN`과 이 문서를 같이 고친다.

## 전체 일정

| 날짜 | 무슨 일 | 우리 일인가 |
|---|---|---|
| 11/19(목) 21:00 | sales 시험 dump·복원 | 업로드 금지 공지만 |
| 11/20(금) | 시험 결과 메일 + 앱 접속 계정 안내 | 확인 |
| 11/25(수) 21:00~22:00 | **sales 컷오버** | ○ 앱 정지→슬랙 |
| 11/28(토) 12:00~16:30 | **rival 컷오버** | ○ 스케줄러 정지→슬랙 |
| 11/28(토) 22:00 | sales 롤백 판단 기한 | ○ |
| 12/1(화) 16:30 | rival 롤백 판단 기한 | ○ |
| 12/6(일)~12/9(수) | 사옥 이사 — **이 워크스테이션은 12/7(월) 이동** | ○ |
| 12/12~13(토·일) | market 시험 복원 (위시켓 문의 중, 미확정) | ○ |
| 12/15(화) | sales·rival dump 역할 만료 | - |
| **12/19(토) 18:00~23:30** | **market 컷오버** (rival 스케줄러도 정지) | ○★ |
| 12/22(화) 23:30 | market 롤백 판단 기한 | ○ |
| 12/23(수) | 위시켓 구축 계약 종료 — 이후 지원 없음 | - |
| 12/26(토) | market dump 역할 만료 (우리가 설정) | ○ |

**올리브영 수집기 24개를 멈추는 날은 12/19 하루뿐이다.**
11/25(sales)는 Render 앱만, 11/28(rival)은 `CmsLab_RivalMonitor`·`CMSLab_RivalScheduler`만
멈춘다 — 둘 다 우리 DB와 무관하니 수집기는 그대로 돌려도 된다.
단 12/19에는 market + rival 둘 다 멈춘다.

## 새 RDS 접속

```
cmslab-prod-peopleit.cdm20imswgki.ap-northeast-2.rds.amazonaws.com:5432
PostgreSQL 17.11 / SSL 필수(rds.force_ssl=1) / sslmode=require
```

열린 출발지: 사옥 `125.143.163.67`, Render `74.220.52.0/24`·`74.220.60.0/24`, 위시켓 서버.
**이 수집 서버의 공인 송신 IP = 125.143.163.67** (2026-11-18 실측, 사옥 IP와 동일).
→ 12/9 이사하면 이 IP가 바뀐다. **새 사옥 회선은 11/20 개통, 고정 IP 계약.**
개통되면 새 IP를 받아 **두 개를 동시에 열어 둔다** — 이사 전후로 끊기지 않고
12/19에 IP 때문에 막힐 일도 없다. 이사 끝나면 옛 IP 제거를 요청한다.

---

# 1. sales_dashboard — 11/25(수) 21:00~22:00

### 사전
- [ ] 11/19 21:00~22:00 업로드 금지 공지
- [ ] 11/20 시험 결과 확인: 테이블 11개 행 수, `item_raw_id_seq` 값(2,139,989 근처)
- [ ] 앱 접속 계정(스키마 소유자)을 받았는지, `public`에 동명 테이블이 없다는 답이 왔는지
- [ ] 시험 복원본에 붙여보기: 운영 앱 말고 임시 서비스나 로컬로 기동 → 로그인 → 업로드 쓰기 1회
- [ ] 새 `DATABASE_URL` 준비 (`sslmode=require` 포함, 비밀번호는 보안 경로로 받은 것)
- [ ] 위시켓 대기 담당자 확인
- [ ] 11/25 rival 풀스캔이 하루 미뤄졌는지 rival 담당에게 확인

### 당일
- [ ] 21:00 Render 앱 정지 (업로드가 진행 중이 아닌지 먼저 확인)
- [ ] 슬랙에 「앱 정지 완료」
- [ ] **위시켓 복원·대사 완료 알림을 기다린다 — 완료 전엔 주소를 바꾸지 마라**
- [ ] `DATABASE_URL` 교체 → 재배포
- [ ] 확인: 앱 기동, 로그인, 업로드 쓰기 1회, 행 수·시퀀스 10개(덤프 시점 값과 비교)

### 직후
- [ ] 담당이 Supabase 앱 역할의 쓰기 권한 회수
- [ ] 롤백 판단 기한: **11/28(토) 22:00**

---

# 2. rival_intel — 11/28(토) 12:00~16:30

### 사전
- [ ] 앱 접속 계정(스키마 소유자)을 받았는지, 위시켓이 rival 시험 복원을 해줄지 답 확인
- [x] 수집기 PC 5432 연결 테스트 (완료)
- [ ] 새 `DATABASE_URL` 준비: 사내 수집기용 + Render 웹 서비스용

### 당일
- [ ] 12:00 전 수집 스케줄러 정지 (수집이 도는 중이 아닌지 확인) → 슬랙에 남김
- [ ] 위시켓 복원·대사 완료를 기다린다
- [ ] 환경변수 교체: 사내 Windows 수집기 + Render 웹 서비스(조회·MCP·Slack 봇) → 재시작·재배포
- [ ] 스케줄러 대신 **수동으로 수집 1회** 실행해서 쓰기 검증
- [ ] 확인: 34개 테이블 행 수, 시퀀스 26개, 대시보드와 봇 정상
- [ ] 스케줄러 재개 (시점은 rival 담당과 정한다. 앞 메일엔 11/29 05:30)

### 직후
- [ ] 담당이 Supabase 쓰기 권한 회수
- [ ] 롤백 판단 기한: **12/1(화) 16:30**
- [ ] 12/19 18:00~23:30에는 market 복원 때문에 **rival 스케줄러를 다시 정지**

---

# 3. market_monitor — 12/19(토) 18:00~23:30 ★

### 사전 (12/19 전)
- [ ] 대시보드 AWS 이전 완료일을 market 담당에게 확인
- [ ] 고정 공인 IP가 정해지면 위시켓에 전달하고 열렸는지 확인
- [ ] **11/20 새 사옥 회선 개통 → 고정 IP 받기 → 위시켓에 전달 (현 IP와 둘 다 열어달라고)**
- [ ] 새 IP가 실제로 열렸는지 확인 (rival 수집기와 market 수집기 24개 모두 해당)
- [ ] 12/9 이사 완료 후 옛 IP `125.143.163.67` 제거 요청
- [ ] **`detail_panels` 승인, `dump_reader` SELECT 추가와 만료 12/26 설정** → 아래 "미처리" 참조
- [ ] 앱 접속 계정(**5개 스키마 소유자 + DB CREATE**)을 받았는지
- [ ] 12/12~13 시험 복원 결과: **복원 소요 시간이 5시간 30분 창에 들어가는지**
- [ ] 새 `DATABASE_URL` 준비: 대시보드, 수집기 24개, MCP 서버, Slack 봇
- [ ] 사전 스냅샷: `python scripts/cutover_verify.py snapshot`
- [ ] 리허설: `.\scripts\cutover_stop.ps1 -WhatIf`
      ⚠️ `-WhatIf` 는 **대상 목록까지만** 확인한다. 실제 정지·정지 확인·프로세스
      점검은 전부 `ShouldProcess` 블록 안이라 리허설에서는 한 줄도 안 돈다.
      리허설이 깨끗한 건 "끌 목록이 맞다" 는 뜻이지 "꺼진다" 가 아니다.

### 당일 (순서 중요)
- [ ] 18:00 전 ① 작업 스케줄러 정지 → `.\scripts\cutover_stop.ps1`
- [ ] ② Slack 봇 정지 (위 스크립트가 같이 한다)
- [ ] ③ 대시보드 재검증 엔드포인트 차단 (`REVALIDATE_SECRET` 비우고 재배포)
- [ ] **`python scripts/cutover_verify.py connections` 로 쓰는 세션이 0인지 확인**
- [ ] 슬랙에 ①~③ 완료를 남김 → **위시켓 덤프 시작**
- [ ] rival 스케줄러도 정지됐는지 확인
- [ ] 복원·대사 완료를 기다린다
- [ ] 환경변수 교체: 대시보드, 수집기 24개, MCP 서버, Slack 봇 → 재시작
- [ ] 확인: 앱 접속, 수동 수집 1회 쓰기, 행 수(36개 테이블)·시퀀스 22개,
      날짜 값이 9시간 어긋나지 않는지 샘플 → `python scripts/cutover_verify.py compare`
- [ ] 이상 없으면 → `.\scripts\cutover_resume.ps1` (스풀 flush + 수집기 재개), 엔드포인트 차단 해제

### 직후
- [ ] 담당이 Supabase 쓰기 권한 회수
- [ ] 롤백 판단 기한: **12/22(화) 23:30** (위시켓 계약이 12/23 종료라 이후엔 지원이 없다)

---

# 롤백이 필요할 때 (공통)

1. 앱이나 스케줄러 정지
2. Supabase 쓰기 권한 복구 (이미 회수했다면)
3. `DATABASE_URL`을 Supabase로 원복 후 재시작
4. **그 사이 새 RDS에만 쌓인 데이터가 있는지 확인** — 있으면 되가져와야 한다

---

# 우리 쪽 준비물 (market)

## 만들어 둔 것

| 파일 | 하는 일 |
|---|---|
| `scripts/migration_reminder.ps1` | 날짜별 슬랙 알림. `OY_MigrationReminder` 가 09/17/20시에 호출 |
| `scripts/cutover_stop.ps1` | 수집기 24개 정지 + **정지 확인(실제 꺼진 수를 다시 읽는다)** + 끄기 전 상태 저장 + 스풀 가동. 작업 이름이 안 맞으면 `exit 1` (알고 넘어가려면 `-Force`). 하나라도 안 꺼지면 슬랙 '완료' 를 **안 보낸다** |
| `scripts/cutover_resume.ps1` | 스풀 flush + 수집기를 **원래 상태로** 복구 (전부 켜지 않는다) |
| `scripts/cutover_verify.py` | `connections` / `snapshot` / `compare` — 전부 읽기 전용 |
| `collector/spool.py` (기존) | DB 없이 순위·프로모션을 파일로 받아 두고 나중에 flush |

## 수집기 24개 (2026-12-02 실측)

⚠️ **작업 이름이 `OY_` 로 시작하는 것만이 아니다.** `CP_*`·`Naver_*` 도 같은 레포에서
`collector.*` 를 돌리고 같은 `.env` 를 읽는다 = **같은 DB에 쓴다.** 2026-11-19에 발견.

```
[올리브영 13]
OY_CompetitorAnalysis  OY_DailyBrief      OY_DetailBiweekly  OY_EventDetector
OY_MCPWarm(5분 반복)    OY_PriceCollector  OY_PromoCollector  OY_Promo_Retry
OY_RankCollector(1시간)  OY_ReviewCollector OY_Review_Retry    OY_Sentinel
OY_SlackBot(10분 반복)

[쿠팡 8]  collector.coupang_pipeline / _rank / _summarizer
CP_Pipeline_AM(07:00)   CP_Pipeline_PM(17:00)
CP_Rank_0000  CP_Rank_0600  CP_Rank_1200  CP_Rank_1800
CP_Summarizer_AM(08:00) CP_Summarizer_PM(18:00)

[네이버 2]  collector.naver_collector
Naver_Collector_AM(09:00)  Naver_Collector_PM(21:00)
```

**컷오버 창(18:00~23:30)과 겹치는 것:** `CP_Rank_1800`·`CP_Summarizer_PM`(18:00),
`Naver_Collector_PM`(21:00). 안 끄면 덤프 도중 옛 DB에 쓴다.
(CP_*·Naver_* 는 `StartWhenAvailable=False` 라 재개할 때 몰아치진 않는다.)

### 우리 DB가 아닌 것 — 건드리지 마라

같은 PC에 rival_intel 것도 있다. `C:\loki_project\cmslab_rival\CellFusionC_intel` 소속이고
**다른 DB다.** 그쪽 컷오버는 그쪽 `tools\cutover_stop.ps1` 이 한다.

```
CmsLab_RivalMonitor   CMSLab_RivalScheduler
CMSLab_Cutover_1125_fullscan
CMSLab_Cutover_1128_tminus / _stop / _restore / _write / _restart   ← 이미 등록됨
```

## DATABASE_URL 을 바꿔야 하는 곳

| 위치 | 쓰는 것 | 현재 |
|---|---|---|
| `.env` | 수집기 24개 + MCP 서버 + Slack 봇 | `aws-0-...pooler.supabase.com:5432` |
| `web/.env.local` | 로컬 웹 개발 | `aws-0-...pooler.supabase.com:5432` |
| Vercel(→ EC2) 환경변수 | 운영 대시보드 | 별도 |

⚠️ **`.env.bak` 은 `aws-1-...` 를 가리킨다 — 다른 DB다.** 복구한다고 이걸 되살리면
엉뚱한 곳에 쓴다. 컷오버 전에 이름을 바꿔 두거나 치워라.

## 덤프 범위 — 38개 전부 넘긴다 (2026-11-23 결정)

**전체 38개를 그대로 덤프한다. 제외 테이블 없음.**

전에는 백업 2개를 빼려고 했는데, 그게 오히려 지뢰였다.
`pg_dump -n oliveyoung` 은 SELECT 권한 없는 테이블을 만나면 **제외하는 게 아니라
덤프 전체를 중단한다.** 그래서 선택지는 둘뿐이었다.

| | 방식 | 위험 |
|---|---|---|
| A | 위시켓에 `--exclude-table` 요청 | 상대가 플래그 하나 빠뜨리면 **12/19 밤 11시에 덤프 실패** |
| **B** | **백업 2개에도 `GRANT SELECT`** | 덤프가 그냥 된다. 14.6MB 가 같이 넘어갈 뿐 |

**B 로 갔다.** 14.6MB 는 전체 1,154MB 의 1.3%, 시간으로 1초다. 그거 아끼자고
토요일 밤에 사람이 실수 안 하기를 기대하는 쪽이 훨씬 비싸다.
**덕분에 위시켓에 보낼 "제외 요청" 메일이 통째로 없어졌다.**

### 백업 2개는 지우지 않았다

| 테이블 | 행 | 현행 `brand_events` 에 **id 가 없는** 행 |
|---|---:|---:|
| `brand_events_backup_20261019` | 22,544 | **20,704 (92%)** |
| `brand_events_backup_20261112` | 30,043 | 117 |
| `brand_events` (현행) | 32,601 | — |

10/19 백업의 92% 는 현행 테이블에 없다. **"안 넘어갈 데이터" 가 아니라
"여기에만 있는 데이터" 다.** 지우면 끝이다.
그리고 **12/22 23:30 최종 롤백 판정까지 구 Supabase 는 원본 그대로 살아 있어야 한다.**

→ **정리는 12/22 판정 통과 후 신규 RDS 쪽에서 한다.** 청소 횟수는 어차피 한 번이다.

### dump_reader 권한 — 2026-11-23 완료

| 시점 | 읽을 수 있는 테이블 |
|---|---|
| 작업 전 | 35 / 38 (`detail_panels`, 백업 2개가 막혀 있었다) |
| `GRANT SELECT ON oliveyoung.detail_panels` 후 | 36 / 38 |
| 백업 2개 `GRANT SELECT` 후 | **38 / 38** |

음성 대조군: `dump_reader` 의 INSERT/UPDATE/DELETE 는 전부 `False` 로 남아 있다.
읽기 전용 그대로다.

> 위시켓이 "dump 역할 읽기 전용 사전 접속 정상 확인" 이라고 회신했지만, 그건
> **접속** 확인이지 38개를 다 읽어본 게 아니다. 실제로 3개가 막혀 있었다.
> 접속 성공을 덤프 성공으로 읽으면 안 된다.

## 🔴 12/19 선행 조건 — 대시보드 서버 IP

**대시보드는 DB 에 직접 붙는다.** `web/lib/db.ts` 가 커넥션 풀을 직접 연다
(`new Pool({ connectionString: process.env.DATABASE_URL })`).
`web/app/api/**` 라우트 9곳도 각자 `Pool` 을 연다. 수집기 PC 를 경유하지 않는다.

지금까지 IP 얘기는 **수집 워크스테이션 하나만** 다뤘다. 이대로 12/19 를 넘기면
**수집은 정상인데 대시보드 화면만 죽는다.**

### 실측 (2026-11-23)

```
RDS 엔드포인트 -> 3.35.201.132   [공인 IP, 사설 서브넷 아님]
5432/tcp       -> 열림 (12ms)
우리 공인 IP   -> 125.143.163.67  (이미 허용 목록에 있다)
```

수집 PC 는 **이미 뚫려 있다.** 남은 건 대시보드다.

| | Supabase (지금) | AWS RDS (12/19 이후) |
|---|---|---|
| 막는 방식 | 비밀번호 + SSL, **IP 제한 없음** | **보안그룹 IP 허용 목록** |
| Vercel 에서 | 아무 IP 에서나 붙는다 | 나가는 IP 가 매번 바뀐다 → **등록할 IP 가 없다** |

"Vercel 이 AWS 에 못 붙는다" 가 아니라 **"허용 목록에 올릴 고정 IP 가 없다"** 다.
그래서 EC2 + Elastic IP 로 가는 것이고, 그게 호스팅 이전의 진짜 이유다.

### 일정 체인 — 하나라도 밀리면 대시보드가 죽는다

```
EC2 이전 (12/12까지)  ->  Elastic IP 확보  ->  위시켓 전달  ->  보안그룹 등록  ->  12/19 컷오버
```

EC2 로 옮긴 직후에는 아직 Supabase 를 본다. **호스팅 이전과 DB 이전을 한꺼번에
터뜨리지 않아도 된다** — 컷오버 전에 EC2 에서 화면이 뜨는지 먼저 검증할 수 있다.

### 위시켓에 보내야 할 IP (현 사옥 것은 이미 등록됨)

| | IP | 언제 |
|---|---|---|
| 수집 PC — 현 사옥 | `125.143.163.67` | ✅ 이미 열려 있음. **유지 요청만** |
| 수집 PC — 신규 사옥 | 미정 | 12/7 이사. **교체가 아니라 추가** 라고 명시할 것 |
| **대시보드 EC2** | 미정 | 12/12 이후. **아직 한 번도 안 알림** |

## 미처리 — 사장님이 직접 돌려야 함

**2026-11-23 기준 없음.** 아래 3건은 모두 처리됐다.

| 항목 | 상태 |
|---|---|
| ALTER ROLE dump_reader VALID UNTIL … | 확인 — 2026-12-31 23:59:59 KST (12/19·12/22 모두 커버) |
| GRANT SELECT ON oliveyoung.detail_panels | 2026-11-23 완료 (35 → 36) |
| GRANT SELECT 백업 2개 | 2026-11-23 완료 (36 → 38) |

남은 것은 DB 가 아니라 **사람이 보내야 하는 것** 이다 — 위 "12/19 선행 조건" 의
IP 2건, 그리고 .env.bak 치우기.

## 스키마 범위 — 2026-11-23 전수 확인

DB 에 스키마가 **14개** 다. 전에 5개만 보고 있었다 (스크립트가 목록을 하드코딩).

| 갖고 간다 (5개) | 테이블 | 용량 | 행(추정) |
|---|---:|---:|---:|
| `oliveyoung` | 22 | 1,092.2 MB | 3,705,846 |
| `coupang` | 6 | 45.9 MB | 158,049 |
| `naver` | 4 | 15.3 MB | 55,087 |
| `amazon` | 4 | 0.2 MB | 98 |
| `sephora` | 2 | 0.1 MB | ~0 |
| **합계** | **38** | **1,153.7 MB** | **3,919,078** |

| 안 갖고 간다 (9개) | 소유자 | 정체 |
|---|---|---|
| `auth`(27) · `storage`(10) · `realtime`(2) · `vault`(1) · `graphql` · `graphql_public` | `supabase_admin` | **Supabase 플랫폼 내부** — RDS 엔 존재 자체가 없다 |
| `pgbouncer` | `pgbouncer` | 커넥션 풀러 내부 |
| `extensions` | `postgres` | 비어 있음 |
| `public` | `pg_database_owner` | **테이블 0개** |

**안 갖고 가는 게 맞다.** `.env` 에 `SUPABASE_*` 키가 하나도 없고 `DATABASE_URL`
만 있다. 앱이 Supabase 클라이언트를 안 쓰고 순수 Postgres 로 붙는다.

**대시보드 로그인도 안 깨진다.** `web/auth.ts` 는 `next-auth` + 구글 OAuth 이고
`@cms-lab.co.kr` 도메인만 통과시킨다. 사용자를 DB 에 저장하지 않으므로
`auth` 스키마 56행은 우리와 무관하다.

> ⚠️ 다만 `AUTH_GOOGLE_ID` / `AUTH_GOOGLE_SECRET` 이 `web/.env.local` 에 **없다**
> (거긴 `DATABASE_URL`, `OPENAI_API_KEY` 뿐). Vercel 환경변수에만 있다는 뜻이라
> **EC2 이전 때 이 둘을 안 가져가면 로그인이 안 된다.** DB 이관이 아니라
> 호스팅 이전 쪽 항목이다.

### 실측 수치 — 위시켓에 보낸 값이 틀렸다

| | 보낸 값 | 실측 (2026-11-23) |
|---|---:|---:|
| 합계 | 1,065 MB | **1,153.7 MB** |
| 최대 테이블 | 835 MB | **859.6 MB** (`oliveyoung.market_rankings`, 본체 567.8 + 인덱스 292) |
| 행 수 | 327만 | **392만** 전체 / 327만 최대 테이블 |

sales(223.8MB · 37.4초) 대비 **5.2배 → 약 3분**. 12/19 작업 창 5시간 30분은
문제가 아니다. 창의 제약은 DB 가 아니라 **수집기 24개 정지 → 검증 → 재개** 다.

### 시퀀스 — bigint 승격 필수 아님

22개 전부 `integer`, 최대 소진 **0.16%**
(`oliveyoung.market_rankings_id_seq` = 3,530,942 / 2,147,483,647).
21억까지 600배 남았다.

다만 위시켓이 sales 에서 bigint 로 올린 `item_raw` 는 104만 행 202MB 였다.
우리 `market_rankings`(327만 행 859.6MB)는 같은 성격이다.
**12/12 시험 복원 때는 빈 DB 라 공짜고, 운영 개시 후엔 860MB 테이블 재작성
(ACCESS EXCLUSIVE 락)이다.** 같이 올려달라고 하는 쪽을 권한다.

## 🔴 12/19 당일 판정 기준 — 복원 후 소유권 재적용

위시켓이 전용 앱 계정 3개를 만들고 `ALTER … OWNER TO` 와
`ALTER DEFAULT PRIVILEGES`, DB 레벨 `CREATE` 를 부여했다.
`market_monitor` 5개 스키마도 전용 DB 에 **미리 생성**해 뒀다.

**그런데 사전 생성한 소유권은 복원하면 덮인다.**
sales 대사표에서 복원 직후 `tableowner` 는 `cmslab_peopleit_restore` 였고,
그 뒤에 따로 `sales_dashboard_app` 으로 바꾼 것이다.
`pg_restore --no-owner` 는 **복원을 실행한 역할**을 소유자로 만들고,
미리 만들어 둔 빈 스키마의 소유자 설정은 그 안에 들어오는 테이블에
상속되지 않는다.

→ 12/19 절차에 **"복원 → `ALTER … OWNER TO market_monitor_app` 재적용"** 이
한 단계로 반드시 들어가야 한다. 빠지면 수집기 24개가 전부 기동 실패한다.

> **당일 판정 기준: 대사표에 `tableowner = market_monitor_app` 이 안 찍히면
> 수집기를 재개하지 않는다.**

## 처리됨 — 2026-11-23

### 1. 쿠팡 래퍼 3개가 파이썬 종료코드를 삼키고 있었다

`scripts/coupang/run_rank.bat` · `run_pipeline.bat` · `run_summarizer.bat` 가
`echo` 로 끝나고 있었다. 배치의 종료코드는 **마지막 명령의 결과**라서
파이썬이 뭘 하든 0 을 돌려줬다.

`collector/coupang_rank.py` 에는 이미 방어가 있었다 — 한 건도 못 받으면
`sys.exit(7)`. 주석에 "2026-11-04 쿠팡 봇 차단으로 3회 연속 0건이었는데 성공으로
남았다" 고 적혀 있다. **그 7 이 래퍼에서 삼켜져서 방어가 무효였다.**

고친 것: 파이썬 직후 `set RC=%ERRORLEVEL%`, 마지막 줄 `exit /b %RC%`.

검증(음성 대조군): 파이썬이 7 을 낼 때 옛 구조 → **0**, 새 구조 → **7**.
파이썬이 0 일 때 새 구조 → **0** (양성 대조군). 쿠팡 서버는 호출하지 않고
스크래치패드의 모의 배치로 확인했다.

올리브영 `scripts/run_*.ps1` 13개는 이미 정상이다
(`if ([int]$global:OY_FAILED -gt 0) { exit 1 }; exit 0`). 구멍은 `.bat` 3개뿐이었다.

> `.bat` 3개는 BOM 없음 · LF · 순수 ASCII 다. 그 성질을 바꾸지 않으려고
> 주석을 영문으로 달았다. 한글을 넣으면 그 파일만 비ASCII 가 된다.

### 2. 남은 문제 — 쿠팡 수집 자체가 3일째 0건 (미해결)

종료코드를 고친 것은 **문제를 보이게 만든 것**이지 고친 게 아니다.
2026-11-23 로그 기준 검색 키워드 전부 "결과 없음", 카테고리 3개 전부 "수집 실패",
`자사 등록 상품 0개 로드`. `OY_Sentinel` 이 "쿠팡 카테고리 순위 신선도 3일 경과" 로
매일 잡고 있었다.

원인 미확인 — 봇 차단으로 보이나 **확인하지 않았다.** 반복 호출이 차단을 악화시킬 수
있어 승인 없이 건드리지 않는다. `_load_our_product_ids` 가 0 을 돌려주는 건도 별건으로
남아 있다.

---

## 처리됨 — 2026-11-19

**① 슬랙 봇이 죽어 있던 것 → 고침.**

`scripts/run_slack_bot.ps1:22` 의 파이썬 경로에 세로탭(0x0B)이 한 글자 섞여 있었다.
`\v` 가 이스케이프로 해석돼 뭉개진 것이다. 그래서 10분마다 재기동을 시도하다
매번 `exit 1` 로 실패했고(`OY_SlackBot` LastTaskResult=1), 봇은 떠 있지 않았다.

```
"$REPO<0x0B>env\Scripts\python.exe"   ← 깨져 있던 바이트
"$REPO\venv\Scripts\python.exe"       ← 고친 것
```

고친 뒤 작업을 돌려 기동 확인: `Bolt app is running!` / 세션 1개.
(프로세스가 2개로 보이는 건 정상 — venv 의 `python.exe` 가 실제 인터프리터를
띄우는 중계기라 부모·자식으로 잡힌다. 슬랙 소켓 연결은 하나다.)

이관 알림(`Send-Slack`)은 웹훅이라 이 건과 무관하게 계속 정상이었다.

**② `cutover_resume.ps1 -Move` 추가.**

이 스크립트는 `DATABASE_URL` 이 아직 supabase 면 거부한다 — 컷오버 때
'주소 안 바꾸고 재개하는 사고' 를 막는 장치다. 그런데 이사(12/7)처럼 DB 는
그대로고 PC 만 껐다 켜는 경우에도 걸려서 재개를 못 했다.
`-Move` 는 그 검사와 1파 검증을 같이 건너뛴다. **이사 때는 `-Move` 하나만 주면 된다.**

**③ `cutover_resume.ps1` 의 작업 디렉터리 버그 수정.**

`python -m collector.spool` 은 현재 폴더에서 패키지를 찾는다. `scripts\` 안에서
스크립트를 돌리면 `ModuleNotFoundError: No module named 'collector'` 로 스풀 반영이
통째로 실패했다. 레포 루트로 `Set-Location` 하도록 고쳤다.

---

# 남은 위험

1. **호스팅 이전이 안 끝나면 12/19에 대시보드가 죽는다.** Vercel Hobby는 고정 송신 IP가
   없어서 RDS 보안 그룹에 못 넣는다. EC2 t4g.small 퍼블릭 서브넷 + EIP ≈ $19/월. 마감 12/12.
2. **시험 복원이 아직 미확정이다.** 1,065MB(`market_rankings` 835MB/327만 행)를 리허설 없이
   5시간 30분 창에 넣는 건 도박이다. 12/12~13 확답을 받아야 한다.
3. **이사(12/6~9, 이 PC는 12/7)가 컷오버 12일 전.**
   IP 쪽은 해소됐다 — 새 회선 11/20 개통 + 고정 IP라 미리 받아서 열어 둘 수 있다.
   **IP가 바뀌어도 수집기 설정은 바꿀 게 없다.** 코드·`.env` 어디에도 IP가 없고
   (호스트명만), 슬랙 봇은 소켓 모드라 인바운드 포트가 필요 없으며, MCP 서버는
   이 PC가 아니라 Vercel에 있다. 전부 나가는 연결이다. 바뀌는 건 상대방
   화이트리스트(RDS 보안그룹) 하나뿐이고 그건 위시켓이 등록한다.

   진짜 걸리는 건 **재부팅**이다.
   - OY_ 13개는 `StartWhenAvailable=True` → 켜면 밀린 실행이 한꺼번에 돈다.
     끄기 전에 `cutover_stop.ps1` 을 쓰면 막힌다.
   - ⚠️ `cutover_resume.ps1` 은 `DATABASE_URL` 이 아직 supabase 면 **거부한다**
     (컷오버용 안전장치). 이사 때 쓰려면 `-Move` 스위치가 필요하다 — 미적용.
   - ⚠️ `run_slack_bot.ps1` 의 파이썬 경로가 깨져 있어 **봇 자동 기동이 안 된다**
     (2026-11-19 발견, 아래 "미처리" 참조). 이사 전에 고쳐야 재부팅 후 살아난다.
   - 12/12~13 시험 복원이 이사 직후다. 그 전에 PC가 돌아와 있어야 한다.
4. **앱 계정이 스키마 OWNER 가 아니면 수집기 전부가 기동 단계에서 죽는다.**
   `collector/sephora_collector.py:71` `CREATE SCHEMA`, `db/coupang_schema.py:62` `ALTER TABLE`,
   `db/coupang_schema.py:47` `CREATE INDEX` — `ALTER`/`CREATE INDEX`는 소유자만 된다.
   (`db/amazon_schema.py` 도 같은 예였으나 아마존 수집 제거와 함께 지웠다. 스키마
   자체는 DB 에 그대로 남아 있으니 소유권 확인 대상에서는 빼지 말 것.)
   `collector/spool.py::flush` 도 `init_db()` 로 DDL을 친다.
5. **파이프라인 429 타임아웃이 아직 안 고쳐졌다.** 컷오버 직전 결손이 "이관 탓"으로 오인된다.
