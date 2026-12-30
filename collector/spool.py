"""DB 가 죽어 있는 동안 수집분을 로컬에 쌓아 둔다.

왜 필요한가:
  순위와 프로모션은 **시계열**이다. 오늘 11시 순위는 11시에만 받을 수 있고,
  지나가면 영영 못 되찾는다. DB 가 멈춰 있는 동안 수집을 쉬면 그 시간만큼이
  데이터에 구멍으로 남는다.

  수집기들은 '가져오기(fetch_*)'와 '저장하기(_save_*)'가 나뉘어 있어서,
  가져오기만 떼어 쓸 수 있다. 그래서 DB 없이 받아 파일로 쌓아 두고,
  DB 가 돌아오면 같은 저장 함수로 밀어 넣는다.

리뷰는 일부러 뺐다. 리뷰는 나중에 다시 긁을 수 있지만 순위는 못 긁는다.
짧은 시간에 할 수 있는 걸 순위·프로모션에 몰아 준다.

    python -m collector.spool collect    # DB 없이 받아 파일로 (매시 실행)
    python -m collector.spool status     # 쌓인 양 확인
    python -m collector.spool flush      # DB 가 살아난 뒤 밀어 넣기
"""
from __future__ import annotations

import argparse
import gzip
import io
import json
import os
import random
import sys
import time
from datetime import date, datetime, timedelta, timezone

from dotenv import load_dotenv

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
load_dotenv()

SPOOL = os.path.join(ROOT, "exports", "_spool")
KST = timezone(timedelta(hours=9))


def _write(kind: str, name: str, payload: dict) -> str:
    d = os.path.join(SPOOL, kind)
    os.makedirs(d, exist_ok=True)
    p = os.path.join(d, name + ".json.gz")
    tmp = p + ".tmp"
    with gzip.open(tmp, "wt", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    os.replace(tmp, p)          # 쓰다 끊겨도 반쪽 파일이 남지 않는다
    return p


# ── 받기 (DB 불필요) ────────────────────────────────────
def collect_rankings() -> tuple[int, int]:
    """(받은 수, 이미 받아서 건너뛴 수).

    건너뛴 수를 같이 돌려주는 건 '0개 받음' 두 가지를 구별하기 위해서다.
    같은 시각에 다시 돌아 전부 건너뛴 것과, 전부 막혀 한 건도 못 받은 것은
    종료 코드가 달라야 한다.
    """
    from collector.rank_collector import CATEGORIES, fetch_ranking, warm_session_retry

    now = datetime.now(KST)
    stamp = f"{now.date()}_{now.hour:02d}"
    done = 0
    skipped = 0
    warm_session_retry()
    for cat_name, disp, flt in CATEGORIES:
        name = f"{stamp}_{cat_name}"
        if os.path.exists(os.path.join(SPOOL, "rankings", name + ".json.gz")):
            print(f"  건너뜀 {cat_name} (이 시각 이미 받음)", flush=True)
            skipped += 1
            continue
        try:
            ranking = fetch_ranking(disp, flt)
        except Exception as e:
            print(f"  {cat_name} 실패: {str(e).splitlines()[0][:60]}", flush=True)
            continue
        _write("rankings", name, {
            "rank_date": str(now.date()), "rank_hour": now.hour,
            "cat_name": cat_name, "ranking": ranking,
        })
        done += 1
        print(f"  {cat_name} {len(ranking)}개", flush=True)
        time.sleep(random.uniform(15, 25))
    return done, skipped


def collect_promos() -> int:
    from collector.promo_collector import (
        OLIVEPICK_CAT, OLIVEPICK_CAT_MONTH, HOTDEAL_CONDITIONS, make_session,
        fetch_event_list, parse_olivepick_catno, parse_brand_events,
        fetch_olivepick, fetch_all_hotdeal)

    today = date.today()
    today_str = today.strftime("%Y%m%d")
    s = make_session()
    done = 0

    # 올영픽 dispCatNo 와 셀퓨전씨 이벤트는 같은 페이지(getEventList.do)에서
    # 나온다. 따로 두 번 받으면 막히는 날 같은 엔드포인트를 두 번 때린다.
    # promo_collector.run() 과 같은 방식으로 한 번만 받아 나눠 쓴다.
    #
    # 어떻게 실패하든 여기서 멈추지 않는다. 같은 달이면 폴백 dispCatNo 로
    # 올영픽을 받아 둘 수 있다 — 망이 한 번 흔들렸다고 그 시각을 통째로
    # 날리면 안 된다. 순위·프로모션은 지나가면 영영 못 되찾는다.
    # 좁게(FetchError 만) 잡으면 타임아웃·ConnectionError 에 폴백까지 같이
    # 날아간다. 예전 fetch_olivepick_catno 는 안에서 그걸 삼키고 None 을
    # 돌려줬으므로, 여기서 넓게 잡아야 그때와 같은 동작이 된다.
    evt_soup = None
    try:
        evt_soup = fetch_event_list(s)
    except Exception as e:
        print(f"  이벤트 목록 조회 실패: {str(e).splitlines()[0][:60]}", flush=True)

    # 여기 보관한 건 나중에 flush 가 그대로 DB 에 넣는다. 받다 만 것·믿을 수
    # 없는 것은 아예 보관하지 않는다 — 파일 이름이 날짜+유형이라 나중 실행이
    # 앞선 완전한 파일을 덮어쓰고, 그게 그대로 그날 스냅샷이 된다.
    try:
        catno = parse_olivepick_catno(evt_soup) if evt_soup is not None else None
        if not catno:
            # promo_collector 와 같은 기준이다. 달이 바뀌면 폴백은 지난달
            # 기획전이라, 그걸 보관해 두면 flush 가 지난달 올영픽을 오늘
            # 데이터로 넣는다. 같은 달일 때만 폴백을 쓴다.
            if today.strftime("%Y-%m") == OLIVEPICK_CAT_MONTH:
                catno = OLIVEPICK_CAT
                print(f"  올영픽 자동 탐색 실패 — 같은 달 폴백 {catno}", flush=True)
            else:
                print(f"  올영픽 건너뜀 — 폴백 {OLIVEPICK_CAT} 은 "
                      f"{OLIVEPICK_CAT_MONTH} 것이라 쓸 수 없다", flush=True)
        if catno:
            items = fetch_olivepick(s, catno)
            if items:
                # 올영픽은 한 페이지라 받았으면 그게 전부다.
                _write("promos", f"{today}_olivepick", {
                    "ptype": "olivepick", "today": str(today),
                    "catno": catno, "items": items, "complete": True})
                done += 1
                print(f"  올영픽 {len(items)}개", flush=True)
    except Exception as e:
        print(f"  올영픽 실패: {str(e).splitlines()[0][:60]}", flush=True)

    for ptype, label, flt in HOTDEAL_CONDITIONS:
        try:
            items, complete = fetch_all_hotdeal(s, today_str, flt)
        except Exception as e:
            print(f"  {label} 실패: {str(e).splitlines()[0][:60]}", flush=True)
            continue
        if items and not complete:
            # 받다 말았다. 보관하지 않는다 — 앞선 실행이 받아 둔 완전한 파일을
            # 덮어쓰면 그 일부가 그날 전부로 들어간다.
            print(f"  {label} 일부({len(items)}개)라 보관하지 않음", flush=True)
            continue
        if items:
            _write("promos", f"{today}_{ptype}", {
                "ptype": ptype, "today": str(today),
                "items": items, "complete": True})
            done += 1
            print(f"  {label} {len(items)}개", flush=True)

    # 브랜드관 이벤트는 그 날짜에만 보이므로 같이 받아 둔다.
    # 위에서 받아 둔 이벤트 목록을 그대로 쓴다 — 다시 받지 않는다.
    if evt_soup is None:
        # '이벤트 없음' 으로 넘어가면 안 된다. 못 본 것과 없는 것은 다르다.
        print("  브랜드 이벤트 건너뜀 — 이벤트 목록을 못 받았다", flush=True)
    else:
        try:
            evts = parse_brand_events(evt_soup)
            if evts:
                _write("promos", f"{today}_brandevents", {
                    "ptype": "brand_events", "today": str(today), "items": evts})
                done += 1
                print(f"  브랜드 이벤트 {len(evts)}개", flush=True)
        except Exception as e:
            print(f"  브랜드 이벤트 실패: {str(e).splitlines()[0][:60]}", flush=True)
    return done


def collect() -> int:
    now = datetime.now(KST)
    print(f"=== 로컬 보관 수집 ({now:%Y-%m-%d %H:%M} KST) ===")
    print("[순위]")
    a, a_skipped = collect_rankings()
    print("[프로모션]")
    b = collect_promos()
    print(f"\n=== 받음: 순위 {a}개 카테고리 · 프로모션 {b}건 ===")
    status()

    # 한 건도 못 받은 영역이 있으면 성공이 아니다. 여기는 DB 가 죽어 있는
    # 동안 구멍을 안 내려고 도는 작업이라, 막혀서 빈손으로 끝난 걸 0 으로
    # 돌려주면 '쌓이고 있다' 고 믿는 사이에 그 시각이 영영 사라진다.
    # ❌ 로 시작해야 _common.ps1 이 이 줄을 슬랙에 그대로 싣는다.
    failed = []
    if a == 0 and a_skipped == 0:      # 이미 받아서 건너뛴 거면 실패가 아니다
        failed.append("순위")
    if b == 0:
        failed.append("프로모션")
    if failed:
        print(f"\n❌ [실패] 한 건도 받지 못했다 — {', '.join(failed)}")
        return 8
    return 0


# ── 현황 ────────────────────────────────────────────────
def status() -> None:
    tot = 0
    for kind in ("rankings", "promos"):
        d = os.path.join(SPOOL, kind)
        if not os.path.isdir(d):
            print(f"  {kind:<10} 없음")
            continue
        fs = [x for x in os.listdir(d) if x.endswith(".json.gz")]
        sz = sum(os.path.getsize(os.path.join(d, x)) for x in fs)
        tot += len(fs)
        hours = sorted({x.rsplit("_", 1)[0] for x in fs})
        print(f"  {kind:<10} 파일 {len(fs):>4}개 · {sz/1024/1024:.1f}MB"
              + (f" · {hours[0][:13]} ~ {hours[-1][:13]}" if hours else ""))
    print(f"  합계 {tot}개 파일")


# ── 밀어 넣기 (DB 필요) ─────────────────────────────────
def flush() -> None:
    from db.schema import get_conn, init_db
    from collector.rank_collector import _save_ranking
    from collector.promo_collector import save_items

    conn = get_conn()
    conn.autocommit = True
    init_db(conn=conn)
    with conn.cursor() as cur:
        # is_competitor 조건을 빠뜨리면 수집된 상품 전부가 자사로 찍힌다.
        # 원본 수집기(promo_collector / rank_collector)와 같은 기준을 써야 한다.
        cur.execute("SELECT goods_no FROM products WHERE is_competitor = FALSE")
        our = {r["goods_no"] for r in cur.fetchall()}
    print(f"자사 {len(our)}개 기준\n")

    moved = os.path.join(SPOOL, "_flushed")
    os.makedirs(moved, exist_ok=True)

    d = os.path.join(SPOOL, "rankings")
    files = sorted(os.listdir(d)) if os.path.isdir(d) else []
    ok = 0
    for fn in files:
        if not fn.endswith(".json.gz"):
            continue
        with gzip.open(os.path.join(d, fn), "rt", encoding="utf-8") as f:
            p = json.load(f)
        try:
            _save_ranking(conn, cur=None,
                          rank_date=date.fromisoformat(p["rank_date"]),
                          rank_hour=p["rank_hour"], cat_name=p["cat_name"],
                          ranking=p["ranking"], our_goods=our)
            os.replace(os.path.join(d, fn), os.path.join(moved, fn))
            ok += 1
        except Exception as e:
            print(f"  {fn} 실패: {str(e).splitlines()[0][:70]}", flush=True)
    print(f"순위 {ok}/{len(files)}건 반영")

    d = os.path.join(SPOOL, "promos")
    files = sorted(os.listdir(d)) if os.path.isdir(d) else []
    ok = 0
    skipped = 0
    for fn in files:
        if not fn.endswith(".json.gz"):
            continue
        with gzip.open(os.path.join(d, fn), "rt", encoding="utf-8") as f:
            p = json.load(f)
        if p["ptype"] == "brand_events":
            continue            # 전용 저장 경로가 따로 있어 건드리지 않는다
        # save_items 는 그날 것을 지우고 새로 넣는다. 끝까지 받은 파일만
        # 그래도 된다. complete 가 없는 건 이 필드가 생기기 전에 받아 둔
        # 파일인데, 그때는 받다 만 것도 그대로 보관했다 — 그걸 믿고 지우면
        # 완전한 스냅샷이 일부로 바뀐다. 확실하지 않으면 건드리지 않는다.
        if p.get("complete") is not True:
            skipped += 1
            print(f"  {fn} 건너뜀 — 끝까지 받은 파일인지 알 수 없다", flush=True)
            continue
        try:
            save_items(conn, p["ptype"], p["items"], our,
                       date.fromisoformat(p["today"]))
            os.replace(os.path.join(d, fn), os.path.join(moved, fn))
            ok += 1
        except Exception as e:
            print(f"  {fn} 실패: {str(e).splitlines()[0][:70]}", flush=True)
    print(f"프로모션 {ok}/{len(files)}건 반영"
          + (f" · {skipped}건 건너뜀(확인 필요)" if skipped else ""))
    conn.close()
    print(f"\n반영한 파일은 {moved} 로 옮겼다 — 지우지 말고 확인 뒤에 치워라")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("phase", choices=["collect", "status", "flush"])
    a = ap.parse_args()
    # collect 가 빈손이면 비0 을 돌려준다. 여기서 안 받아 주면 run_spool.ps1 이
    # 성공으로 보고 작업 스케줄러에 0x0 으로 남는다.
    sys.exit({"collect": collect, "status": status, "flush": flush}[a.phase]() or 0)


if __name__ == "__main__":
    main()
