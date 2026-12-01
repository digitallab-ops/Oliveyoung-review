"""컷오버 전후 대사(對査) — 옮긴 게 그대로인지 기계로 확인한다.

왜 필요한가:
    2026-12-19 컷오버는 한 번뿐이고 대안 일정이 없다(구축 계약 12/23 종료).
    롤백 판단 기한은 12/22 23:30 이다. 그때까지 "제대로 옮겨졌나"를
    눈으로 훑어서 판단할 수는 없다. 테이블 38개, 시퀀스 22개다.

    그래서 끄기 직전에 한 번 재고, 복원 뒤에 다시 재서 숫자로 비교한다.
    **읽기만 한다. 어떤 것도 쓰지 않는다.**

    python scripts/cutover_verify.py connections  # 지금 DB 에 누가 붙어 있나
    python scripts/cutover_verify.py snapshot     # 컷오버 직전 (옛 DB)
    python scripts/cutover_verify.py compare      # 복원 뒤 (새 DB, .env 교체 후)

connections 를 왜 먼저 쓰나:
    수집기를 껐어도 **이미 돌던 프로세스는 연결을 쥐고 있을 수 있다.**
    그 상태에서 "①~③ 완료" 를 슬랙에 남기면, 위시켓이 덤프를 뜨는 동안
    우리 쪽이 옛 DB 에 계속 쓴다. 그 쓴 것은 새 DB 에 없다 — 데이터가 엇갈린다.
    그래서 공지 전에 DB 에 직접 물어서 '우리 세션이 0개' 인 걸 확인한다.

타임존 주의:
    수집기는 db/schema.py::_set_kst 로 세션마다 SET TIME ZONE 'Asia/Seoul' 을 건다.
    그래서 수집기가 쓴 naive timestamp 는 KST, 웹이 쓴 AI 캐시 값은 UTC 다.
    위시켓과 "변환하지 않고 값 그대로" 로 합의했으므로 max(timestamp) 는
    한 글자도 달라지면 안 된다. 9시간 어긋나면 변환된 것이다.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import psycopg2  # noqa: E402
from db.schema import DATABASE_URL  # noqa: E402

SCHEMAS = ("oliveyoung", "coupang", "amazon", "naver", "sephora")
LOG_DIR = os.path.join(ROOT, "logs")


def _connect():
    # _set_kst 를 타지 않는 맨 연결을 쓴다. 대사는 저장된 값 자체를 봐야 하고,
    # 세션 타임존이 끼면 양쪽을 같은 조건으로 비교할 수 없다.
    return psycopg2.connect(DATABASE_URL)


def _where() -> str:
    """지금 보고 있는 DB 의 호스트. 비밀번호는 찍지 않는다."""
    import re
    m = re.search(r"@([^:/?]+)", DATABASE_URL)
    return m.group(1) if m else "(파싱 실패)"


# ── 누가 붙어 있나 ──────────────────────────────────────
def cmd_connections() -> None:
    print(f"대상 DB 호스트: {_where()}\n")
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("""
                select pid, usename, application_name, client_addr::text,
                       state, to_char(backend_start,'MM-DD HH24:MI:SS'),
                       to_char(state_change,'MM-DD HH24:MI:SS'),
                       left(coalesce(query,''), 60)
                from pg_stat_activity
                where datname = current_database()
                  and pid <> pg_backend_pid()
                order by backend_start
            """)
            rows = cur.fetchall()
    finally:
        conn.close()

    if not rows:
        print("다른 세션 없음. 덤프를 떠도 안전하다.")
        return

    print(f"다른 세션 {len(rows)}개:\n")
    hdr = f"{'PID':>7}  {'사용자':<16} {'앱':<22} {'상태':<20} {'시작':<15} 쿼리"
    print(hdr)
    print("-" * len(hdr))
    writing = 0
    for pid, user, app, addr, state, started, changed, q in rows:
        mark = ""
        if state and state != "idle":
            mark = "  <<< 활동 중"
            writing += 1
        print(f"{pid:>7}  {(user or '?'):<16} {(app or '-')[:22]:<22} "
              f"{(state or '?'):<20} {started:<15} {q.strip()[:50]}{mark}")

    print()
    if writing:
        print(f"!! 활동 중인 세션이 {writing}개 있다. 덤프를 뜨면 데이터가 엇갈린다.")
        print("!! 아직 '①~③ 완료' 를 슬랙에 남기지 마라.")
        print("!! scripts\\cutover_stop.ps1 을 다시 돌리거나 프로세스를 끊어라.")
        sys.exit(1)
    print("전부 idle 이다. 쓰는 세션은 없다.")
    print("(대시보드 커넥션 풀은 idle 로 남아 있을 수 있다 — 쓰지는 않는다)")


# ── 재기 ────────────────────────────────────────────────
def measure(quiet: bool = False) -> dict:
    out: dict = {"taken_at": datetime.now().isoformat(timespec="seconds"),
                 "host": _where(), "tables": {}, "sequences": {}, "timestamps": {}}
    conn = _connect()
    try:
        with conn.cursor() as cur:
            cur.execute("select current_setting('server_version'), current_database()")
            out["server_version"], out["database"] = cur.fetchone()

            cur.execute("""
                select n.nspname, c.relname
                from pg_class c join pg_namespace n on n.oid = c.relnamespace
                where c.relkind = 'r' and n.nspname = any(%s)
                order by 1, 2
            """, (list(SCHEMAS),))
            tables = cur.fetchall()

            if not quiet:
                print(f"테이블 {len(tables)}개 세는 중 "
                      f"(market_rankings 327만 행이라 몇 초 걸린다)...", flush=True)
            for schema, table in tables:
                key = f"{schema}.{table}"
                try:
                    cur.execute(f'select count(*) from "{schema}"."{table}"')
                    out["tables"][key] = cur.fetchone()[0]
                except Exception as e:
                    conn.rollback()
                    out["tables"][key] = f"ERROR: {str(e).splitlines()[0][:60]}"
                if not quiet:
                    print(f"  {key:<45} {out['tables'][key]}", flush=True)

            cur.execute("""
                select n.nspname, c.relname
                from pg_class c join pg_namespace n on n.oid = c.relnamespace
                where c.relkind = 'S' and n.nspname = any(%s)
                order by 1, 2
            """, (list(SCHEMAS),))
            for schema, seq in cur.fetchall():
                key = f"{schema}.{seq}"
                try:
                    cur.execute(f'select last_value from "{schema}"."{seq}"')
                    out["sequences"][key] = cur.fetchone()[0]
                except Exception as e:
                    conn.rollback()
                    out["sequences"][key] = f"ERROR: {str(e).splitlines()[0][:60]}"

            cur.execute("""
                select n.nspname, c.relname, a.attname
                from pg_attribute a
                join pg_class c on c.oid = a.attrelid
                join pg_namespace n on n.oid = c.relnamespace
                join pg_type t on t.oid = a.atttypid
                where c.relkind = 'r' and n.nspname = any(%s)
                  and t.typname = 'timestamp' and a.attnum > 0 and not a.attisdropped
                order by 1, 2, 3
            """, (list(SCHEMAS),))
            for schema, table, col in cur.fetchall():
                key = f"{schema}.{table}.{col}"
                try:
                    cur.execute(f'select max("{col}")::text from "{schema}"."{table}"')
                    out["timestamps"][key] = cur.fetchone()[0]
                except Exception as e:
                    conn.rollback()
                    out["timestamps"][key] = f"ERROR: {str(e).splitlines()[0][:60]}"
    finally:
        conn.close()
    return out


def cmd_snapshot() -> None:
    os.makedirs(LOG_DIR, exist_ok=True)
    print(f"대상 DB 호스트: {_where()}\n")
    data = measure()
    path = os.path.join(
        LOG_DIR, f"cutover_snapshot_{datetime.now():%Y%m%d_%H%M%S}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, default=str)
    print(f"\n저장: {path}")
    print(f"  테이블 {len(data['tables'])} · 시퀀스 {len(data['sequences'])}"
          f" · timestamp 컬럼 {len(data['timestamps'])}")
    print("\n복원이 끝나면 .env 의 DATABASE_URL 을 새 RDS 로 바꾸고:")
    print("  python scripts/cutover_verify.py compare")


def _latest_snapshot():
    found = sorted(glob.glob(os.path.join(LOG_DIR, "cutover_snapshot_*.json")))
    return found[-1] if found else None


def cmd_compare(path) -> None:
    path = path or _latest_snapshot()
    if not path or not os.path.exists(path):
        print("사전 스냅샷이 없다. 컷오버 전에 snapshot 을 떴어야 한다.")
        sys.exit(1)
    with open(path, encoding="utf-8") as f:
        before = json.load(f)

    print(f"사전 스냅샷: {path}")
    print(f"  뜬 시각: {before['taken_at']}")
    print(f"  원본   : {before.get('host')} / PostgreSQL {before.get('server_version')}")
    print(f"  대상   : {_where()}")
    if before.get("host") == _where():
        print("\n!! 사전 스냅샷과 같은 DB 를 보고 있다.")
        print("!! .env 의 DATABASE_URL 을 새 RDS 로 바꾸고 다시 실행해라.")
        sys.exit(1)
    print()

    after = measure()
    problems = []

    def section(title, b, a, kind):
        print(f"\n=== {title} ===")
        only_b = sorted(set(b) - set(a))
        only_a = sorted(set(a) - set(b))
        same = diff = 0
        for k in sorted(set(b) & set(a)):
            if b[k] == a[k]:
                same += 1
            else:
                diff += 1
                print(f"  다름    {k}")
                print(f"          전: {b[k]}")
                print(f"          후: {a[k]}")
                problems.append(f"{kind} 불일치: {k} ({b[k]} → {a[k]})")
        for k in only_b:
            print(f"  없어짐  {k}  (전: {b[k]})")
            problems.append(f"{kind} 누락: {k}")
        for k in only_a:
            print(f"  새로생김 {k}  (후: {a[k]})")
        print(f"  일치 {same} · 불일치 {diff} · 누락 {len(only_b)} · 추가 {len(only_a)}")

    section("행 수", before["tables"], after["tables"], "행 수")
    section("시퀀스 현재값", before["sequences"], after["sequences"], "시퀀스")
    section("timestamp 최대값 (변환되면 안 된다)",
            before["timestamps"], after["timestamps"], "timestamp")

    print("\n" + "=" * 62)
    if problems:
        print(f"문제 {len(problems)}건")
        for p in problems[:30]:
            print(f"  - {p}")
        if len(problems) > 30:
            print(f"  ... 외 {len(problems) - 30}건")
        print("\n해석:")
        print("  행 수가 늘었다 → 컷오버 뒤에 수집이 돌았을 수 있다. 시각을 확인해라.")
        print("  행 수가 줄었다 → 덤프가 덜 떠졌다. 위시켓에 즉시 알려라.")
        print("  없어짐          → 제외 3개(backup 2개 + detail_panels)면 정상이다.")
        print("  timestamp 9시간 어긋남 → 타임존 변환이 일어났다. 합의 위반이다.")
        print("\n롤백 판단 기한: 2026-12-22(화) 23:30")
        sys.exit(1)
    print("전부 일치. 행 수·시퀀스·timestamp 이상 없음.")


def main() -> None:
    ap = argparse.ArgumentParser(description="컷오버 전후 대사 (읽기 전용)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("connections", help="지금 DB 에 붙어 있는 세션을 본다")
    sub.add_parser("snapshot", help="현재 DB 를 재서 파일로 남긴다")
    c = sub.add_parser("compare", help="스냅샷과 현재 DB 를 비교한다")
    c.add_argument("--snapshot", help="비교할 스냅샷 파일 (기본: 가장 최근 것)")
    args = ap.parse_args()

    if args.cmd == "connections":
        cmd_connections()
    elif args.cmd == "snapshot":
        cmd_snapshot()
    else:
        cmd_compare(args.snapshot)


if __name__ == "__main__":
    main()
