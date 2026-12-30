"""
경쟁사 상품 리뷰 수집기
- products 테이블의 is_competitor=true 중 '최근 랭킹에 나온' 상품의 리뷰를 수집
- 상품당 목표 150개 (3가지 정렬을 번갈아, 기존 리뷰 스킵)
- 실행: python -m collector.competitor_pipeline
"""
import os
import sys
import random
import time
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()
sys.path.append(os.path.dirname(os.path.dirname(__file__)))

from db.schema import get_conn, init_db, insert_review, get_existing_review_ids
from collector import pipeline as P
from collector.pipeline import fetch_new_review_ids, fetch_review_detail, revalidate_vercel

# 상품당 목표 리뷰 수.
#
# 예전엔 500 이었다. 그런데 이 리뷰를 쓰는 쪽은 둘뿐이고, 둘 다 500 이 필요 없다.
#   - summarizer._sample_reviews: max_total=40 — 40개만 뽑아 모델에 준다
#   - competitor_analysis_generator: 카테고리별 상위 8개 상품의 키워드 빈도
# 경쟁사 2,349개 × 500개는 리뷰 104만 건을 더 받는다는 뜻이고, 주 120분이면
# 2.2년짜리 일이다. 끝나지 않는 설계였다.
#
# 150 으로 줄이면서 pipeline.fetch_new_review_ids 의 반환 순서를 번갈아 섞도록
# 고쳤다. 예전엔 150개를 잘라도 전부 '도움순'이라 낮은 평점이 한 개도 안 들어왔다.
# 이제 150개면 세 정렬에서 50개씩 들어와, 500개를 받던 때(부정 리뷰 상품당 20개)
# 보다 부정 신호가 오히려 많다.
MAX_REVIEWS_PER_PRODUCT = 150

# 이 run 이 리뷰 API 를 때릴 최소 간격.
#
# 2026-12-12·19·26 (토) 이 run 이 각각 5,386 / 6,434 / 7,381 건을 받고 낮
# 12시쯤 끝난 뒤, 같은 날 16:00 과 17:10 의 자사 리뷰 수집이 '첫 요청부터'
# 429 였다. 12/19·12/26 은 다음날 06:00 까지 막혀 있다가 07:10 에 풀렸다.
# 받은 양이 늘수록 막힌 시간도 길어졌다 — IP 쿼터를 이 run 이 다 쓴 것이다.
# 12/11 에 이 수집기를 120분으로 늘리기 전(상품 2개·300건)에는 그날 16:00 이
# 멀쩡했다. 늘린 다음 토요일인 12/12 부터 매주 터졌다.
#
# 낭비를 먼저 걷어냈다: fetch_new_review_ids 에 max_ids 를 넘겨 상품당
# cursor 요청이 약 30번에서 6번으로 준다(1,500개 받아 1,350개 버리던 것).
# 받는 리뷰는 글자 하나 안 줄었다 — 정렬별 50/50/50 그대로다.
#
# 이 run 은 시간(120분)으로 끊긴다. 그래서 간격을 넓히면 주당 처리 상품 수가
# 준다. 12/26 실측(상품 52개·요청 8,941건·1.24 req/s)을 기준으로 계산하면:
#
#   간격    주 상품    주 요청       요청률
#   0.8s    52개(-0%)  7,671(-14%)  1.09 req/s
#   0.9s    46개(-11%) 6,834(-24%)  0.97 req/s   ← 지금 값
#   1.1s    38개(-27%) 5,609(-37%)  0.79 req/s
#
# 0.9 를 골랐다. 요청량을 1/4 줄이면서 처리량은 11%만 내준다. 1.1 은 남은
# 1,044개를 5개월에서 7개월로 미뤄 과하다.
#
# 다만 이건 완치가 아니라 여유를 만드는 것이다. 쿼터가 '속도'가 아니라 '하루
# 총량'으로 걸려 있다면(막힌 시간이 받은 양에 비례해 길어진 걸 보면 그쪽이다)
# 진짜 답은 토요일 한 번에 몰아 받지 말고 평일로 쪼개는 것이다. 그건 작업
# 스케줄러를 건드리는 일이라 여기서 하지 않았다.
MIN_INTERVAL_COMPETITOR = 0.9

# 랭킹에 안 나오는 경쟁사는 뒤로 미룬다. 2,349개 중 1,000개 가까이가 최근 30일
# 랭킹에 한 번도 안 나왔다. 그런 상품의 리뷰를 500개씩 모으느라 정작 지금
# 싸우고 있는 상품을 못 보고 있었다. 다시 랭킹에 들면 자동으로 대상이 된다.
RANKED_WITHIN_DAYS = 30

# '더 볼 게 없다'고 판정한 상품을 다시 들여다보기까지의 간격.
# 사이트 리뷰가 150개보다 적은 상품은 영원히 목표에 못 닿아, 이게 없으면
# 매 run 마다 정렬 3개를 처음부터 다시 훑는다(상품당 요청 ~30회).
RECHECK_AFTER_DAYS = 14

# 차단/오류로 접은 run 의 종료 코드. pipeline.run 과 같은 값을 쓴다.
#
# 왜 필요한가: 이 모듈은 어떻게 끝나든 return 0 이었다. 그래서 첫 상품부터
# 429 로 막혀 리뷰를 한 건도 못 받은 run 도 exit 0 으로 끝나고, _common.ps1 이
# 슬랙에 "[OY] OK CompetitorPipeline 완료" 를 보냈다. 같은 조건에서
# pipeline.run 은 7 로 끝낸다 — 비0 이어야 작업 스케줄러와 슬랙이 장애를 본다.
EXIT_BLOCKED = 7


def _pick_targets(cur):
    """이번 run 이 볼 상품. 적게 가진 것부터."""
    cur.execute(
        """
        SELECT p.goods_no, p.goods_name, COALESCE(rc.n, 0) AS have
        FROM products p
        JOIN (
            SELECT DISTINCT goods_no FROM market_rankings
            WHERE rank_date >= CURRENT_DATE - %(days)s
        ) rk ON rk.goods_no = p.goods_no
        LEFT JOIN (
            SELECT goods_no, count(*) AS n FROM reviews GROUP BY goods_no
        ) rc ON rc.goods_no = p.goods_no
        WHERE p.is_competitor = true
          AND COALESCE(rc.n, 0) < %(target)s
          AND (p.reviews_fetched_at IS NULL
               OR p.reviews_fetched_at < CURRENT_DATE - %(recheck)s)
        ORDER BY COALESCE(rc.n, 0) ASC, p.goods_no
        """,
        {"days": RANKED_WITHIN_DAYS,
         "target": MAX_REVIEWS_PER_PRODUCT,
         "recheck": RECHECK_AFTER_DAYS},
    )
    return list(cur.fetchall())


def _stamp(conn, goods_no):
    """'이 상품은 지금 받을 만큼 받았다'를 기록한다. 확정된 결과에만 부른다."""
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE products SET reviews_fetched_at = CURRENT_DATE WHERE goods_no = %s",
            (goods_no,),
        )


def _fetch_was_confirmed(status) -> bool:
    """직전 fetch 가 '사이트가 제대로 답해 준' 결과인가.

    3개 정렬이 전부 200 을 받았고, 막히거나 받다 만 정렬이 하나도 없어야 한다.
    부분 차단(일부 정렬만 429), 받다가 끊긴 정렬, 요청 오류가 여기서 걸린다.

    왜 필요한가: 빈 리스트 하나로는 '더 볼 게 없다'와 '반쪽만 받았다'를 구분할
    수 없었다. 구분 못 한 채 _stamp 를 찍어서, 리뷰 0개인 상품이 14일 동안
    대상에서 빠졌다. db/schema.py 의 reviews_fetched_at 주석대로 확정된
    결과에만 찍는다.
    """
    return (status["blocked_sorts"] == 0
            and status["cut_sorts"] == 0
            and status["sorts"] > 0
            and status["ok_sorts"] == status["sorts"])


def run(minutes: int = 0, limit: int = 0):
    print(f"=== 경쟁사 리뷰 수집 시작 ({datetime.now().strftime('%Y-%m-%d %H:%M')}) ===\n")
    P.set_min_interval(MIN_INTERVAL_COMPETITOR)
    print(f"  리뷰 API 요청 간격 {MIN_INTERVAL_COMPETITOR}s 이상 "
          f"· 상품당 최대 {MAX_REVIEWS_PER_PRODUCT}개\n")
    deadline = time.monotonic() + minutes * 60 if minutes else None

    conn = get_conn()
    conn.autocommit = True
    try:
        init_db(conn=conn)

        with conn.cursor() as cur:
            targets = _pick_targets(cur)

        if not targets:
            print("이번 run 에서 볼 상품이 없다 — 최근 랭킹 경쟁사는 모두 목표치를 채웠다.")
            return 0

        print(f"최근 {RANKED_WITHIN_DAYS}일 랭킹에 나온 경쟁사 중 "
              f"목표({MAX_REVIEWS_PER_PRODUCT}개) 미달: {len(targets)}개")
        print("적게 가진 상품부터 본다.\n")

        existing_ids = get_existing_review_ids(conn=conn)
        total_new = 0
        done = 0
        blocked_streak = 0
        blocked_abort = False
        attempted = 0        # fetch_new_review_ids 를 실제로 부른 상품 수
        confirmed = 0        # 그중 3개 정렬이 전부 정상 응답한 상품 수
        site_served = False  # 이 run 에서 서버가 리뷰 행을 한 번이라도 줬는가
        empty_pending = []   # 200 인데 빈 목록 — 판정을 run 끝으로 미룬 상품

        for i, product in enumerate(targets):
            goods_no = product["goods_no"]
            name = (product["goods_name"] or goods_no)[:35]
            have = product["have"]

            # 스스로 멈춘다. taskkill 에 잘리면 마무리 요약이 안 남고, 그러면
            # 어디까지 했는지 로그만 봐서는 알 수 없다.
            if deadline and time.monotonic() > deadline:
                print(f"\n  [시간] {minutes}분을 다 썼다. {i+1}/{len(targets)} 에서 접는다.")
                break
            if limit and done >= limit:
                print(f"\n  [한도] 상품 {limit}개를 처리했다. {i+1}/{len(targets)} 에서 접는다.")
                break

            # 쓸 만큼만 받는다. 어차피 아래에서 [:150-have] 로 자른다.
            new_ids = fetch_new_review_ids(
                goods_no, existing_ids,
                max_ids=max(1, MAX_REVIEWS_PER_PRODUCT - have))
            attempted += 1
            status = dict(P._LAST_FETCH_STATUS)
            if status["rows_seen"] > 0:
                # 서버가 리뷰를 주기는 했다 = 이 run 은 막혀 있지 않다.
                site_served = True

            # 세 정렬이 전부 막혔다. 계속 두드리면 차단만 깊어진다.
            # pipeline.run 과 같은 판단 기준을 쓴다.
            if P._LAST_FETCH_BLOCKED:
                blocked_streak += 1
                if blocked_streak >= P.MAX_BLOCKED_STREAK:
                    print(f"\n  [중단] 연속 {blocked_streak}개 상품이 3개 정렬 모두 "
                          f"429/무응답 — 올리브영이 요청을 막고 있다.")
                    print(f"  {i+1}/{len(targets)} 에서 접는다. 남은 상품은 다음 run 이 이어받는다.")
                    blocked_abort = True
                    break
                print(f"  ({i+1}/{len(targets)}) {name} — 막힘 {blocked_streak}회")
                continue
            blocked_streak = 0

            confirmed_fetch = _fetch_was_confirmed(status)
            if confirmed_fetch:
                confirmed += 1

            if not new_ids:
                if not confirmed_fetch:
                    # 부분 차단이거나 요청 오류다. 빈 손인 이유가 '더 볼 게
                    # 없어서'가 아니므로 도장을 찍지 않는다 — 찍으면 보유 0개인
                    # 상품이 14일 동안 대상에서 빠진다.
                    bad = (status["sorts"] - status["ok_sorts"]) + status["cut_sorts"]
                    print(f"  ({i+1}/{len(targets)}) {name} — 정렬 {bad}/{status['sorts']}개가 "
                          f"막히거나 끊김 (보유 {have}개) · 도장 보류")
                elif status["rows_seen"] == 0:
                    # 3개 정렬이 전부 200 인데 리뷰 목록이 비어서 왔다.
                    # '리뷰가 정말 0개인 상품'과 '소프트 차단'이 똑같이 생겼다.
                    # 상품 하나만 봐서는 못 가르니 run 끝으로 판정을 미룬다
                    # (대상이 '적게 가진 것부터'라 0개 상품이 맨 앞에 와서,
                    #  이 시점엔 아직 비교할 증거가 없다).
                    print(f"  ({i+1}/{len(targets)}) {name} — 리뷰 목록이 비어 있다 "
                          f"(보유 {have}개) · 판정 보류")
                    empty_pending.append(goods_no)
                else:
                    # 행은 왔는데 전부 이미 가진 리뷰다. 사이트에 더 이상
                    # 새 리뷰가 없다 — 목표에 못 닿아도 여기까지가 전부다.
                    print(f"  ({i+1}/{len(targets)}) {name} — 신규 없음 (보유 {have}개)")
                    _stamp(conn, goods_no)
                continue

            new_ids = new_ids[:MAX_REVIEWS_PER_PRODUCT - have]

            print(f"  ({i+1}/{len(targets)}) {name} — 보유 {have}, 신규 {len(new_ids)}개 수집 중...")
            saved = 0
            for review_id in new_ids:
                detail = fetch_review_detail(review_id)
                if detail:
                    insert_review(detail, goods_no, conn=conn)
                    existing_ids.add(review_id)
                    total_new += 1
                    saved += 1
                time.sleep(random.uniform(0.3, 0.7))

            print(f"    -> {saved}개 저장 (누적 {have + saved})")
            if have + saved >= MAX_REVIEWS_PER_PRODUCT:
                _stamp(conn, goods_no)
            done += 1
            time.sleep(random.uniform(2.0, 3.5))

        # 미뤄 둔 '빈 목록' 상품들. 이 run 의 다른 상품이 리뷰 행을 받아 왔다면
        # 사이트는 우리를 막고 있지 않은 것이고, 그러면 저 상품은 정말 리뷰가
        # 0개다 — 그때만 도장을 찍는다. 이게 없으면 리뷰 0개인 상품을 매 run
        # 마다 다시 훑어(상품당 cursor 요청 3회) 쿼터를 깎는다.
        # 한 행도 못 받은 run 이면 소프트 차단일 수 있어 전부 그대로 둔다.
        # 차단으로 접은 run 도 마찬가지다. 앞에서 정상으로 받았더라도, 빈 목록을
        # 본 그 시점이 이미 막히기 시작한 때였을 수 있다. 다음 run 이 다시 본다.
        if empty_pending:
            if site_served and not blocked_abort:
                for gn in empty_pending:
                    _stamp(conn, gn)
                print(f"\n  빈 목록 {len(empty_pending)}개 — 이 run 의 다른 상품은 "
                      f"정상 수신했으므로 '리뷰 없음'으로 확정했다.")
            else:
                why = ("이 run 이 차단으로 접혔다" if blocked_abort
                       else "이 run 은 리뷰를 한 행도 못 받았다 — 소프트 차단일 수 있다")
                print(f"\n  [보류] 빈 목록 {len(empty_pending)}개 — {why}. "
                      f"도장을 찍지 않는다. 다음 run 이 다시 본다.")

        left = len(targets) - (i + 1) if targets else 0
        print(f"\n=== 완료 - 신규 {total_new:,}개 저장 / 상품 {done}개 처리"
              f"{f' / 남은 상품 {left}개' if left > 0 else ''} ===")
        if total_new > 0:
            revalidate_vercel()

        # 차단으로 접었으면 성공이 아니다. 0 으로 끝내면 _common.ps1 이
        # "[OY] OK CompetitorPipeline 완료" 를 슬랙에 보내고, 아무것도 못 받은
        # run 이 정상으로 남는다. pipeline.run 과 같은 코드로 끝낸다.
        if blocked_abort:
            print("\n❌ [실패] 올리브영이 요청을 막아 중간에 접었다 "
                  f"— 상품 {done}개 처리 / 신규 {total_new:,}개.")
            return EXIT_BLOCKED

        # 시간·한도로 접은 run 도 마찬가지다. 손댄 상품에서 쓸 만한 응답을
        # 하나도 못 받았으면 이 run 은 한 일이 없다.
        #
        # 왜 따로 보는가: 완전 차단이면 상품 하나가 전멸하는 데 약 48초라,
        # 연속 3회(중단 판정)에 닿기 전에 시간 분기가 먼저 걸리는 길이 있다.
        # 그 길로 빠지면 첫 요청부터 막힌 run 이 exit 0 으로 끝나고 슬랙에
        # "OK 완료" 가 간다. 소프트 차단(전부 200 + 빈 목록)도 같다 —
        # 중단 판정에 아예 안 걸리므로 여기서만 잡힌다.
        #
        # 정상으로 받다가 시간을 다 쓴 run 은 여기 걸리지 않는다. 시간 소진
        # 자체는 실패가 아니다. 다만 '손댄 상품이 전부 리뷰 0개'인 run 도
        # 같이 실패로 잡힌다 — 최근 30일 랭킹에 오른 경쟁사가 리뷰 0개일 일은
        # 사실상 없어, 그 경우는 소프트 차단으로 보는 편이 안전하다.
        if attempted and confirmed == 0:
            print(f"\n❌ [실패] 손댄 상품 {attempted}개가 전부 차단/오류였다 "
                  f"— 리뷰를 한 건도 받지 못했다.")
            return EXIT_BLOCKED
        if attempted and not site_served:
            print(f"\n❌ [실패] 손댄 상품 {attempted}개 모두 리뷰 목록이 비어서 왔다 "
                  f"— 응답은 200 이지만 소프트 차단으로 본다.")
            return EXIT_BLOCKED
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--minutes", type=int, default=0,
                    help="이 시간을 넘기면 상품 사이에서 스스로 멈춘다 (0=제한 없음)")
    ap.add_argument("--limit", type=int, default=0,
                    help="이번 run 에서 처리할 최대 상품 수 (0=제한 없음)")
    a = ap.parse_args()
    sys.exit(run(minutes=a.minutes, limit=a.limit) or 0)
