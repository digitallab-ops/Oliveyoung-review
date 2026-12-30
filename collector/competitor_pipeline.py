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

    3개 정렬이 전부 '리뷰 응답다운 응답'(data.goodsReviewList 가 목록)을
    받았고, 막히거나 받다 만 정렬이 하나도 없어야 한다. 부분 차단(일부 정렬만
    429), 받다가 끊긴 정렬, 요청 오류, 200 으로 온 오류 JSON·차단 페이지가
    여기서 걸린다.

    왜 필요한가: 빈 리스트 하나로는 '더 볼 게 없다'와 '반쪽만 받았다'를 구분할
    수 없었다. 구분 못 한 채 _stamp 를 찍어서, 리뷰 0개인 상품이 14일 동안
    대상에서 빠졌다. db/schema.py 의 reviews_fetched_at 주석대로 확정된
    결과에만 찍는다.
    """
    return (status["blocked_sorts"] == 0
            and status["cut_sorts"] == 0
            and status["sorts"] > 0
            and status["ok_sorts"] == status["sorts"])


# 사이트가 지금 리뷰를 주는지 물어볼 '대조 상품'을 몇 개 중에서 고를 것인가.
# 하나로 고정하면 하필 그 상품이 사이트에서 내려갔을 때 모든 run 이 영영
# 차단으로 보인다.
PROBE_CANDIDATES = 5


def _site_serves_reviews(conn, existing_ids):
    """지금 리뷰 목록 API 가 리뷰를 돌려주기는 하는가. 못 물어보면 None.

    '보유 0개 + 3개 정렬 전부 봉투 멀쩡한 빈 목록'은 두 가지가 똑같이 생겼다.
    사이트에 리뷰가 정말 없는 상품이거나, 전 상품에 빈 목록을 주는 차단이거나.
    그 상품의 응답만으로는 가를 수 없다.

    같은 run 의 다른 상품을 근거로 삼는 것도 틀렸다. 그 상품을 본 시각과
    빈 목록을 본 시각이 다르고, 리뷰가 정말 0개인 상품만 들어 있는 run 은
    근거가 영영 안 생겨 그 상품들을 매 run 마다 다시 훑게 된다.

    그래서 답을 아는 상품에 직접 물어본다. 우리가 리뷰를 수백 건 가진 상품은
    사이트에도 리뷰가 있다 — 그 리뷰를 바로 이 엔드포인트에서 받았다.
    그런 상품까지 빈 목록으로 오면 빈 목록은 답이 아니라 차단이다.

    cursor 요청 3번(정렬당 1페이지)이면 끝난다. run 당 한 번만 부른다.
    """
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT goods_no FROM reviews
            GROUP BY goods_no
            ORDER BY count(*) DESC, goods_no
            LIMIT %(n)s
            """,
            {"n": PROBE_CANDIDATES},
        )
        candidates = [r["goods_no"] for r in cur.fetchall()]
    if not candidates:
        return None

    goods_no = random.choice(candidates)
    print(f"\n  대조 상품 {goods_no} 에 물어본다 — 사이트가 리뷰를 주고 있는가?")
    fetch_new_review_ids(goods_no, existing_ids, max_ids=1)
    return P._LAST_FETCH_STATUS["rows_seen"] > 0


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
        attempted = 0      # fetch_new_review_ids 를 실제로 부른 상품 수
        confirmed = 0      # 그중 3개 정렬이 전부 리뷰 응답을 준 상품 수
        detail_tried = 0   # 리뷰 상세를 받아 보려 한 횟수
        detail_ok = 0      # 그중 실제로 받아온 횟수
        empty_pending = []  # 빈 목록으로 와서 판정을 run 끝으로 미룬 상품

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

            # 우리가 가진 리뷰는 바로 이 엔드포인트에서 받은 것이다. 그런데
            # 3개 정렬이 전부 '리뷰 0개'라고 답했다면 앞뒤가 안 맞는다 —
            # 봉투만 멀쩡한 차단으로 보고 확정에서 뺀다. 상품 하나로 판단할 수
            # 있는 신호라, 이 run 의 다른 상품이 어땠는지는 보지 않는다.
            contradicts_db = (confirmed_fetch and have > 0
                              and status["rows_seen"] == 0)
            if contradicts_db:
                confirmed_fetch = False

            if confirmed_fetch:
                confirmed += 1

            if not new_ids:
                if contradicts_db:
                    print(f"  ({i+1}/{len(targets)}) {name} — 보유 {have}개인데 "
                          f"사이트는 리뷰가 없다고 한다 · 도장 보류")
                elif not confirmed_fetch:
                    # 부분 차단이거나 요청 오류다. 빈 손인 이유가 '더 볼 게
                    # 없어서'가 아니므로 도장을 찍지 않는다 — 찍으면 보유 0개인
                    # 상품이 14일 동안 대상에서 빠진다.
                    bad = (status["sorts"] - status["ok_sorts"]) + status["cut_sorts"]
                    print(f"  ({i+1}/{len(targets)}) {name} — 정렬 {bad}/{status['sorts']}개가 "
                          f"막히거나 끊김 (보유 {have}개) · 도장 보류")
                elif status["rows_seen"] == 0:
                    # 3개 정렬이 전부 '리뷰 응답다운 응답'으로 빈 목록을 줬고,
                    # 우리도 이 상품 리뷰를 가진 적이 없다. 사이트에 리뷰가
                    # 없는 상품으로 보이지만, 전 상품에 빈 목록을 주는 차단도
                    # 똑같이 생겼다 — 이 응답만으로는 못 가른다.
                    #
                    # 찍어 두지 않으면 매 run 마다 다시 훑는다. 대상이 '적게
                    # 가진 것부터'라 이런 상품이 늘 맨 앞에 와서 뒤 상품
                    # 차례가 오지 않는다. 그렇다고 그냥 찍으면 차단당한 run 이
                    # 보유 0개 상품을 14일 동안 안 보게 만든다.
                    #
                    # 그래서 판정만 run 끝으로 미룬다. 거기서 답을 아는 대조
                    # 상품에 물어보고 확정한다(_site_serves_reviews).
                    print(f"  ({i+1}/{len(targets)}) {name} — 리뷰 목록이 "
                          f"비어서 왔다 · 판정 보류")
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
                detail_tried += 1
                if detail:
                    detail_ok += 1
                    insert_review(detail, goods_no, conn=conn)
                    existing_ids.add(review_id)
                    total_new += 1
                    saved += 1
                time.sleep(random.uniform(0.3, 0.7))

            print(f"    -> {saved}개 저장 (누적 {have + saved})")
            # 목표를 채웠어도 반쪽짜리 응답으로 채운 것이면 찍지 않는다.
            # 막힌 정렬이 있었다면 거기 있던 리뷰는 아직 못 본 것이고,
            # 이 run 은 어차피 실패로 끝난다 — 실패한 run 이 '다 받았다'를
            # 남기면 안 된다. 150개를 채운 상품은 도장이 없어도 다음 run 의
            # 대상 조회(보유 < 150)에서 빠지므로 잃는 것도 없다.
            if confirmed_fetch and have + saved >= MAX_REVIEWS_PER_PRODUCT:
                _stamp(conn, goods_no)
            done += 1
            time.sleep(random.uniform(2.0, 3.5))

        # 이 run 이 차단으로 끝났다는 걸 이미 아는 경우. 미뤄 둔 빈 목록은
        # 그대로 버린다 — 앞쪽이 정상이었더라도, 빈 목록을 본 그 시점이 이미
        # 막히기 시작한 때였을 수 있다. 도장을 하루 늦게 찍는 쪽이, 보유
        # 0개인 상품을 14일 동안 안 보는 쪽보다 싸다. 다음 run 이 다시 본다.
        run_blocked = blocked_abort or bool(detail_tried and detail_ok == 0)

        # 미뤄 둔 판정을 여기서 확정한다. 시간·한도로 접힌 run 도 여기를 지난다.
        soft_blocked = False
        if empty_pending and run_blocked:
            print(f"\n  [보류] 빈 목록 {len(empty_pending)}개 — 이 run 이 차단으로 "
                  f"끝났다. 도장을 찍지 않는다. 다음 run 이 다시 본다.")
        elif empty_pending:
            serving = _site_serves_reviews(conn, existing_ids)
            if serving:
                for gn in empty_pending:
                    _stamp(conn, gn)
                print(f"  대조 상품은 리뷰를 정상으로 돌려줬다 — 빈 목록 "
                      f"{len(empty_pending)}개를 '사이트에도 리뷰가 없다'로 확정했다.")
            elif serving is None:
                print(f"  [보류] 빈 목록 {len(empty_pending)}개 — 대조할 상품이 "
                      f"없어 확인하지 못했다. 다음 run 이 다시 본다.")
            else:
                # 리뷰를 수백 건 가진 상품까지 빈 목록이다. 이 run 이 받은
                # 빈 목록은 '리뷰가 없다'는 답이 아니라 차단이었다.
                soft_blocked = True
                print(f"  [보류] 빈 목록 {len(empty_pending)}개 — 대조 상품까지 "
                      f"빈 목록으로 왔다. 도장을 찍지 않는다.")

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

        # 리뷰 ID 는 받았는데 상세를 한 건도 못 받았다. 상세 엔드포인트가
        # 막힌 것이다. 이걸 0 으로 끝내면 "OK 완료 | 신규 0개" 가 간다.
        if detail_tried and detail_ok == 0:
            print(f"\n❌ [실패] 리뷰 상세 {detail_tried}건을 요청해 한 건도 "
                  f"받지 못했다 — 상세 엔드포인트가 막혀 있다.")
            return EXIT_BLOCKED

        # 전 상품이 200 + 봉투 멀쩡한 빈 목록으로 왔고, 답을 아는 대조
        # 상품까지 그랬다. 중단 판정(3연속 전멸)에는 아예 안 걸리므로 여기서만
        # 잡힌다 — 안 잡으면 "OK 완료 | 신규 0개" 가 슬랙에 간다.
        if soft_blocked:
            print(f"\n❌ [실패] 리뷰 목록이 빈 채로 돌아온다 — 응답은 200 이지만 "
                  f"소프트 차단이다 (빈 목록 {len(empty_pending)}개).")
            return EXIT_BLOCKED

        # 시간·한도로 접은 run 도 마찬가지다. 손댄 상품에서 쓸 만한 응답을
        # 하나도 못 받았고 저장한 것도 없으면 이 run 은 한 일이 없다.
        #
        # 왜 따로 보는가: 완전 차단이면 상품 하나가 전멸하는 데 약 48초라,
        # 연속 3회(중단 판정)에 닿기 전에 시간 분기가 먼저 걸리는 길이 있다.
        # 그 길로 빠지면 첫 요청부터 막힌 run 이 exit 0 으로 끝나고 슬랙에
        # "OK 완료" 가 간다.
        #
        # 정상으로 받다가 시간을 다 쓴 run 은 여기 걸리지 않는다. 시간 소진
        # 자체는 실패가 아니다. 리뷰가 정말 0개인 상품만 본 run 도 걸리지
        # 않는다 — 그건 사이트가 제대로 답해 준 결과다(confirmed 에 센다).
        if attempted and confirmed == 0 and total_new == 0:
            print(f"\n❌ [실패] 손댄 상품 {attempted}개가 전부 차단/오류였다 "
                  f"— 리뷰를 한 건도 받지 못했다.")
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
