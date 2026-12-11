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

# 랭킹에 안 나오는 경쟁사는 뒤로 미룬다. 2,349개 중 1,000개 가까이가 최근 30일
# 랭킹에 한 번도 안 나왔다. 그런 상품의 리뷰를 500개씩 모으느라 정작 지금
# 싸우고 있는 상품을 못 보고 있었다. 다시 랭킹에 들면 자동으로 대상이 된다.
RANKED_WITHIN_DAYS = 30

# '더 볼 게 없다'고 판정한 상품을 다시 들여다보기까지의 간격.
# 사이트 리뷰가 150개보다 적은 상품은 영원히 목표에 못 닿아, 이게 없으면
# 매 run 마다 정렬 3개를 처음부터 다시 훑는다(상품당 요청 ~30회).
RECHECK_AFTER_DAYS = 14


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


def run(minutes: int = 0, limit: int = 0):
    print(f"=== 경쟁사 리뷰 수집 시작 ({datetime.now().strftime('%Y-%m-%d %H:%M')}) ===\n")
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

            new_ids = fetch_new_review_ids(goods_no, existing_ids)

            # 세 정렬이 전부 막혔다. 계속 두드리면 차단만 깊어진다.
            # pipeline.run 과 같은 판단 기준을 쓴다.
            if P._LAST_FETCH_BLOCKED:
                blocked_streak += 1
                if blocked_streak >= P.MAX_BLOCKED_STREAK:
                    print(f"\n  [중단] 연속 {blocked_streak}개 상품이 3개 정렬 모두 "
                          f"429/무응답 — 올리브영이 요청을 막고 있다.")
                    print(f"  {i+1}/{len(targets)} 에서 접는다. 남은 상품은 다음 run 이 이어받는다.")
                    break
                print(f"  ({i+1}/{len(targets)}) {name} — 막힘 {blocked_streak}회")
                continue
            blocked_streak = 0

            if not new_ids:
                # 사이트에 더 이상 새 리뷰가 없다. 목표에 못 닿아도 여기까지가 전부다.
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

        left = len(targets) - (i + 1) if targets else 0
        print(f"\n=== 완료 - 신규 {total_new:,}개 저장 / 상품 {done}개 처리"
              f"{f' / 남은 상품 {left}개' if left > 0 else ''} ===")
        if total_new > 0:
            revalidate_vercel()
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
