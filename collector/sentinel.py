"""데이터 파이프라인 파수꾼 — 각 수집 단계가 실제로 데이터를 남겼는지 검증한다.

수집기가 exit 0으로 끝나도 결과가 0건이면 파이프라인은 죽은 것이다.
올영픽이 2026-08~09 두 달간 조용히 끊겼던 것이 정확히 이 경우였다
(dispCatNo 형식 변경 → 0건 수집 → exit 0 → 알림 없음).

사용법:
    python -m collector.sentinel              # 전체 점검
    python -m collector.sentinel olivepick    # 특정 단계만
    python -m collector.sentinel --quiet      # 실패 시에만 Slack 발송
    python -m collector.sentinel --json       # 판정 결과만 JSON 으로 (슬랙 발송 없음)

--json 은 신호등(scripts/run_traffic_light.ps1)이 읽는다. 신호등은 점검을
새로 하지 않는다 — 판정 기준은 아래 CHECKS 한 벌뿐이다.

종료 코드:
    0   전 항목 통과
    10  점검을 끝까지 돌렸고 이상을 찾았다 (이미 슬랙에 보냈다)
    1   그 밖에 — 파이썬이 traceback 으로 죽은 경우가 전부 여기다

10 을 따로 둔 이유: traceback 으로 죽어도 파이썬은 1 로 끝난다. '이상을 찾았다'
를 1 로 돌려주면 둘이 같은 값이 되고, 파수꾼이 아예 못 돈 날이 '늘 그렇듯 점검
몇 개 걸렸겠지' 로 읽혀 신호등에서 초록으로 지나간다(scripts/_common.ps1 의
$OY_SELF_REPORT_CODE 와 같은 값이다).

수집기 안에서:
    from collector.sentinel import verify
    verify('olivepick')
"""

import os
import sys
import json
import urllib.request
from dataclasses import dataclass, field

from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from db.schema import get_conn  # noqa: E402

load_dotenv()


@dataclass
class Check:
    stage: str          # 수집 단계 키
    label: str          # 사람이 읽는 이름
    sql: str            # 숫자 하나를 반환하는 쿼리
    threshold: float
    mode: str = 'min'   # 'min' = 이 값 미만이면 실패 / 'max' = 초과하면 실패
    unit: str = '건'
    hint: str = ''      # 실패 시 어디를 봐야 하는지
    # 실패했을 때 '무엇이' 걸렸는지 한 줄씩 보여줄 쿼리.
    # 숫자만 울리면 결국 DB를 뒤져야 해서 아무도 안 본다.
    detail_sql: str = ''

    def failed(self, value: float) -> bool:
        return value < self.threshold if self.mode == 'min' else value > self.threshold


# ── 점검 정의 ────────────────────────────────────────────
# threshold는 "이 정도도 안 나오면 확실히 고장"인 보수적 하한으로 잡는다.
# 정상치의 절반 수준 → 자연 변동으로 인한 거짓 경보를 피한다.

# ── 랭킹 수집이 성한 날만 센다 ───────────────────────────
# 2026-12-29 에 올리브영 403 으로 하루 24시각 중 5시각밖에 못 받았다. 그 상태로
# 이탈·급락을 그대로 재면 '상품이 빠졌다'가 아니라 '우리가 못 봤다'를 울린다 —
# 그날 아쿠아티카 쿨링 썬스크린이 딱 한 시각에만 잡혀 "64위 → 100위 급락"으로
# 올라왔다. 표본 1개짜리였다. 반대로 같은 날 '어드밴스드 클리어 썬스크린 이탈'은
# 진짜였다(12/25~28 은 수집이 90% 정상이었는데도 9시각 → 1~5시각으로 빠졌다).
# 그래서 수집을 끊는 게 아니라, 못 믿을 날의 판정만 보류한다.
#
# 시각 수만 세면 안 된다. 12-29 에는 9시각이 '있었'지만 대부분 카테고리 8개 중
# 2~4개뿐이었다. 그래서 카테고리 6개 이상 받은 '온전한 시각'만 센다.
# 오늘은 아직 안 끝났으니 24 와 비교할 수 없다 — 지금까지 흐른 시간(span) 중
# 몇 %를 온전히 받았는지로 본다. 4시간은 지나야 판정한다.
MIN_FULL_HOURS = 18     # 지난 날 기준. 정상 24, 막히던 12/25~28 에도 21~22 였다.
MIN_CATS_PER_HOUR = 6   # 카테고리 8개 중
TODAY_RATIO = 0.75      # 오늘은 흐른 시간의 75% 이상

# 창(window)만 바꿔 끼워 쓴다. 이탈은 45일, 급락은 이틀이면 된다.
_GATE = """hr AS (
                 SELECT rank_date, rank_hour, COUNT(DISTINCT category_name) AS cats
                 FROM market_rankings
                 WHERE rank_date > CURRENT_DATE - %d
                 GROUP BY rank_date, rank_hour
               ), cov AS (
                 SELECT rank_date,
                        COUNT(*) FILTER (WHERE cats >= %d) AS full_hrs,
                        MAX(rank_hour) - MIN(rank_hour) + 1 AS span
                 FROM hr GROUP BY rank_date
               ), good_day AS (
                 SELECT rank_date FROM cov
                 WHERE (rank_date < CURRENT_DATE AND full_hrs >= %d)
                    OR (rank_date = CURRENT_DATE AND span >= 4
                        AND full_hrs >= span * %s)
               )"""


def _gate(window_days: int) -> str:
    return _GATE % (window_days, MIN_CATS_PER_HOUR, MIN_FULL_HOURS, TODAY_RATIO)


CHECKS: list[Check] = [
    # ── 랭킹 ──
    Check(
        stage='rank', label='시장 랭킹 오늘 수집',
        sql="SELECT COUNT(*) FROM market_rankings WHERE rank_date = CURRENT_DATE",
        threshold=300, unit='행',
        hint='rank_collector — 카테고리별 Top100. 정상 600~800행',
    ),
    Check(
        stage='rank', label='시장 랭킹 신선도',
        sql="SELECT COALESCE(CURRENT_DATE - MAX(rank_date), 999) FROM market_rankings",
        threshold=1, mode='max', unit='일 경과',
        hint='rank_collector가 매시간 돌아야 함',
    ),
    # 전체 행수만 보면 한 카테고리가 죽어도 나머지가 채워서 통과해버린다.
    # 맨즈에딧이 2026-09-16 이후 13일간 0건으로 조용히 끊겼던 사례.
    Check(
        stage='rank', label='카테고리별 수집 끊김',
        sql="""SELECT COALESCE(MAX(CURRENT_DATE - last_seen), 0) FROM (
                 SELECT category_name, MAX(rank_date) AS last_seen
                 FROM market_rankings GROUP BY category_name
               ) t""",
        threshold=2, mode='max', unit='일 경과',
        hint='특정 카테고리만 0건 수집되고 있다 — rank_collector 로그에서 해당 카테고리 확인',
    ),

    # ── 자사 순위 변동 ──
    # 여기까지는 '수집기가 도는가'만 봤다. 수집은 멀쩡한데 자사 상품이 랭킹에서
    # 사라지는 건 아무도 알려주지 않았다 — 실제로 147일째 안 보이는 상품이 있다.
    # 올영픽 이탈을 감지하듯(아래) 랭킹 이탈도 감지한다.
    Check(
        stage='rank', label='자사 랭킹 이탈',
        # '지금 없다'가 아니라 '최근까지 있다가 빠졌다'를 본다. 단종된 상품까지
        # 세면 매일 같은 숫자가 울려 아무도 안 보게 된다. 3~10일 창이라
        # 새로 빠진 것만 잡히고, 10일이 지나면 저절로 조용해진다.
        #
        # '랭크됐다'를 하루 1스냅샷으로 세면 안 된다. market_rankings 는 매시간
        # Top100 을 찍으므로(카테고리당 하루 24스냅샷) 90~100위 경계에서 두세 시간
        # 스친 것도 "그날 랭킹에 있었다"가 된다. 그러면 한 번 스치는 것 자체가
        # 3일 뒤 경보를 보장한다 — 스친 날이 MAX(rank_date) 가 되기 때문이다.
        # 2026-11-25 실측: 현행 기준 7건 중 6건이 이 경우였고(마지막 랭크일에
        # 24번 중 2~3번, 76~99위), 3일 이상 공백 248건 중 216건(87%)이 결국
        # 랭킹에 복귀했다. 그중 147건은 경보 창(3~10일) 안에서 돌아왔다.
        #
        # 그래서 하루 6스냅샷(≈6시간) 이상 머문 날만 '랭크됨'으로 치고,
        # 그렇게 머문 날이 최근 40일 중 6일 이상인 '안정 랭커'만 이탈 판정 대상에 둔다.
        # 같은 날 실측으로 문턱값을 골랐다 — 6스냅/10일은 조용하지만 진짜 하락
        # (아쿠아티카 쿨링 썬스크린: 10월 일평균 5.9스냅샷·69위 → 11월 2.8스냅샷·85위)
        # 까지 놓쳤고, 6스냅/6일은 그것만 남기고 노이즈 6건을 걷어냈다.
        #
        # 공백은 달력 날짜가 아니라 '제대로 수집된 날' 로 센다. 수집이 막힌 날을
        # 날짜로 세면, 사흘 막히는 것만으로 안정 랭커 전부가 이탈로 울린다.
        # 막혀 있는 동안 gap_days 는 멈춰 있다가 수집이 돌아오면 다시 흐른다.
        sql=f"""WITH {_gate(45)}, solid AS (
                 SELECT mr.goods_no, mr.rank_date
                 FROM market_rankings mr
                 JOIN products p ON p.goods_no = mr.goods_no
                 JOIN good_day g ON g.rank_date = mr.rank_date
                 WHERE p.is_competitor = false
                 GROUP BY mr.goods_no, mr.rank_date
                 HAVING COUNT(*) >= 6
               ), last_seen AS (
                 SELECT goods_no, MAX(rank_date) AS d,
                        COUNT(*) FILTER (WHERE rank_date > CURRENT_DATE - 40) AS solid_days
                 FROM solid
                 GROUP BY goods_no
               ), gap AS (
                 SELECT ls.*,
                        (SELECT COUNT(*) FROM good_day g WHERE g.rank_date > ls.d) AS gap_days
                 FROM last_seen ls
               )
               SELECT COUNT(*) FROM gap
               WHERE gap_days BETWEEN 3 AND 10 AND solid_days >= 6""",
        threshold=0, mode='max', unit='개',
        hint='랭킹에 꾸준히(하루 6시간+) 머물다 빠진 자사 상품. 단종이면 무시, 아니면 노출·가격·리뷰를 보라',
        detail_sql=rf"""WITH {_gate(45)}, solid AS (
                        SELECT mr.goods_no, mr.rank_date
                        FROM market_rankings mr
                        JOIN products p ON p.goods_no = mr.goods_no
                        JOIN good_day g ON g.rank_date = mr.rank_date
                        WHERE p.is_competitor = false
                        GROUP BY mr.goods_no, mr.rank_date
                        HAVING COUNT(*) >= 6
                      ), last_seen AS (
                        SELECT goods_no, MAX(rank_date) AS d,
                               COUNT(*) FILTER (WHERE rank_date > CURRENT_DATE - 40) AS solid_days
                        FROM solid
                        GROUP BY goods_no
                      ), gap AS (
                        SELECT ls.*,
                               (SELECT COUNT(*) FROM good_day g WHERE g.rank_date > ls.d) AS gap_days
                        FROM last_seen ls
                      )
                      SELECT gap.gap_days::text || '일째 (수집된 날 기준, 마지막 '
                             || gap.d::text || ') · 40일 중 '
                             || gap.solid_days::text || '일 체류',
                             LEFT(REGEXP_REPLACE(p.goods_name, '\[[^]]*\]', '', 'g'), 32)
                      FROM gap JOIN products p ON p.goods_no = gap.goods_no
                      WHERE gap.gap_days BETWEEN 3 AND 10 AND gap.solid_days >= 6
                      ORDER BY gap.d""",
    ),
    Check(
        stage='rank', label='자사 순위 급락',
        # 30계단을 기준으로 잡은 건 실측 때문이다. 최근 30일 기준 하루
        # 20계단+ 0~2건 / 30계단+ 0~2건 / 50계단+ 0~1건.
        # 20은 잦아 묻히고 50은 드물어 놓친다.
        #
        # 어제나 오늘 둘 중 하나라도 수집이 성치 않으면 아예 비교하지 않는다.
        # 최고순위는 그날 받은 스냅샷 중 제일 좋은 것이라, 표본이 줄면 반드시
        # 나빠 보인다. 안 받은 것과 밀린 것을 구별할 방법이 없다.
        sql=f"""WITH {_gate(2)}, best AS (
                 SELECT mr.goods_no, mr.rank_date, MIN(mr.rank_position) AS r
                 FROM market_rankings mr
                 JOIN products p ON p.goods_no = mr.goods_no
                 JOIN good_day g ON g.rank_date = mr.rank_date
                 WHERE p.is_competitor = false
                   AND mr.rank_date >= CURRENT_DATE - 1
                 GROUP BY mr.goods_no, mr.rank_date
               )
               SELECT COUNT(*)
               FROM best t
               JOIN best y ON y.goods_no = t.goods_no AND y.rank_date = t.rank_date - 1
               WHERE t.rank_date = CURRENT_DATE AND t.r - y.r >= 30""",
        threshold=0, mode='max', unit='개',
        hint='전일 대비 최고순위가 30계단 이상 밀린 자사 상품. 경쟁사 기획전·가격 변동을 먼저 보라',
        detail_sql=rf"""WITH {_gate(2)}, best AS (
                        SELECT mr.goods_no, mr.rank_date, MIN(mr.rank_position) AS r
                        FROM market_rankings mr
                        JOIN products p ON p.goods_no = mr.goods_no
                        JOIN good_day g ON g.rank_date = mr.rank_date
                        WHERE p.is_competitor = false AND mr.rank_date >= CURRENT_DATE - 1
                        GROUP BY mr.goods_no, mr.rank_date
                      )
                      SELECT y.r::text || '위 → ' || t.r::text || '위',
                             LEFT(REGEXP_REPLACE(p.goods_name, '\[[^]]*\]', '', 'g'), 32)
                      FROM best t
                      JOIN best y ON y.goods_no = t.goods_no AND y.rank_date = t.rank_date - 1
                      JOIN products p ON p.goods_no = t.goods_no
                      WHERE t.rank_date = CURRENT_DATE AND t.r - y.r >= 30
                      ORDER BY t.r - y.r DESC""",
    ),

    # ── 프로모션 (올영픽이 끊겼던 지점) ──
    Check(
        stage='olivepick', label='올영픽 오늘 수집',
        sql="""SELECT COUNT(*) FROM promo_items
               WHERE promo_type = 'olivepick' AND collected_at::date = CURRENT_DATE""",
        threshold=50, unit='개',
        hint='promo_collector — dispCatNo 형식이 또 바뀌었을 수 있음. 정상 200~300개',
    ),
    Check(
        stage='olivepick', label='오늘의 특가 수집',
        sql="""SELECT COUNT(*) FROM promo_items
               WHERE promo_type = 'today_deal' AND collected_at::date = CURRENT_DATE""",
        threshold=5, unit='개',
        hint='promo_collector — 정상 20~30개',
    ),

    # ── 이벤트 감지 ──
    # 올영픽은 월 단위 큐레이션이라 입점/이탈은 월이 바뀔 때 한 번만 나온다.
    # '며칠 지났나'로 보면 매달 중순부터 말일까지 거짓 경보가 켜진 채로 있게 되고,
    # 늘 켜진 경보는 아무도 보지 않는다 — 올영픽이 두 달 죽어 있던 이유가 그거였다.
    # 그래서 '이번 달 치가 나왔나'를 보고, 안 나왔으면 며칠 연체인지를 센다.
    Check(
        stage='event', label='올영픽 이탈 감지 (이번 달)',
        sql="""SELECT CASE
                 -- 비교 기준이 될 이전 달 수집분이 없으면 애초에 낼 수 없다
                 WHEN NOT EXISTS (
                     SELECT 1 FROM promo_items
                     WHERE promo_type = 'olivepick'
                       AND TO_CHAR(collected_at, 'YYYY-MM') < TO_CHAR(CURRENT_DATE, 'YYYY-MM')
                 ) THEN 0
                 -- 이번 달 치가 이미 나왔으면 정상
                 WHEN EXISTS (
                     SELECT 1 FROM brand_events
                     WHERE event_type = 'olivepick_exit'
                       AND TO_CHAR(event_date, 'YYYY-MM') = TO_CHAR(CURRENT_DATE, 'YYYY-MM')
                 ) THEN 0
                 -- 월초 며칠은 아직 안 돌았을 수 있다
                 ELSE GREATEST(EXTRACT(DAY FROM CURRENT_DATE)::int - 3, 0)
               END""",
        threshold=0, mode='max', unit='일 연체',
        hint='event_detector — 월 경계에서만 나온다. 연체면 detect_olivepick_changes 확인',
    ),
    Check(
        stage='event', label='올영픽 입점 감지 (이번 달)',
        sql="""SELECT CASE
                 -- 비교 기준이 될 이전 달 수집분이 없으면 애초에 낼 수 없다
                 WHEN NOT EXISTS (
                     SELECT 1 FROM promo_items
                     WHERE promo_type = 'olivepick'
                       AND TO_CHAR(collected_at, 'YYYY-MM') < TO_CHAR(CURRENT_DATE, 'YYYY-MM')
                 ) THEN 0
                 -- 이번 달 치가 이미 나왔으면 정상
                 WHEN EXISTS (
                     SELECT 1 FROM brand_events
                     WHERE event_type = 'olivepick_entry'
                       AND TO_CHAR(event_date, 'YYYY-MM') = TO_CHAR(CURRENT_DATE, 'YYYY-MM')
                 ) THEN 0
                 -- 월초 며칠은 아직 안 돌았을 수 있다
                 ELSE GREATEST(EXTRACT(DAY FROM CURRENT_DATE)::int - 3, 0)
               END""",
        threshold=0, mode='max', unit='일 연체',
        hint='event_detector — 월 경계에서만 나온다',
    ),

    # ── 리뷰 ──
    Check(
        # 들어오는 물만 보고 수도관이 어디 꽂혔는지는 안 봤다.
        # 아래 두 점검은 '리뷰가 들어왔나'만 묻는다. 수집 대상 목록이 굳어도
        # 그 안에서 리뷰는 계속 들어오므로 둘 다 통과한다. 실제로 브랜드관
        # 상품 목록이 2026-05-07 부터 403 으로 7개월간 갱신되지 않는 동안
        # 파수꾼 25개 점검 중 어느 것도 울리지 않았고, 그사이 올라온 신제품
        # 11종은 리뷰가 한 건도 안 모였다. 그래서 '분모' 를 따로 본다.
        stage='review', label='자사 상품 목록 갱신',
        sql="""SELECT COALESCE(CURRENT_DATE - MAX(last_seen), 999)
               FROM products WHERE is_competitor = false""",
        threshold=3, mode='max', unit='일 경과',
        hint='pipeline 1단계 — 올리브영 브랜드관 상품 목록. 매 run 마다 last_seen 이 '
             '오늘로 갱신돼야 한다. 멈춰 있으면 목록을 못 받고 DB 기존 목록으로 '
             '폴백 중이다 — logs/collector_pipeline_*.log 에서 "브랜드관 목록을 못 받았다" 를 찾아보라',
        detail_sql="""SELECT last_seen::text, COUNT(*)::text || '개'
                      FROM products WHERE is_competitor = false
                      GROUP BY 1 ORDER BY 1 DESC LIMIT 5""",
    ),
    Check(
        stage='review', label='리뷰 수집 신선도',
        sql="SELECT COALESCE(CURRENT_DATE - MAX(collected_at)::date, 999) FROM reviews",
        threshold=2, mode='max', unit='일 경과',
        hint='pipeline — 매일 오전 6시 수집',
    ),

    # ── 돌았는데 0건 ──
    # 신선도 점검(위)은 '언제 마지막으로 들어왔나'만 본다. 수집기가 차단당해
    # 0건을 받고도 exit 0 으로 정상 종료하면, 기준일이 지나야 울린다.
    # 실제로 리뷰가 403 으로 사흘간 0건이었는데 아무도 몰랐다.
    # 그래서 '양'을 따로 본다. 하루치만 보면 수집 시각 전에 점검이 돌 때
    # 헛울리므로 2일 합계로 본다 — 이틀 연속 0 이어야 울린다.
    Check(
        stage='review', label='리뷰 수집량 (2일)',
        sql="""SELECT COUNT(*) FROM reviews
               WHERE collected_at >= CURRENT_DATE - 1""",
        threshold=10, unit='건',
        hint='정상 하루 42~129건. 0에 가까우면 차단이다 — '
             'logs/collector_pipeline_*.log 에서 403 을 찾아보라',
        detail_sql="""SELECT DATE(collected_at)::text, COUNT(*)::text || '건'
                      FROM reviews WHERE collected_at >= CURRENT_DATE - 4
                      GROUP BY 1 ORDER BY 1 DESC""",
    ),
    Check(
        stage='price', label='가격 수집량 (2일)',
        sql="""SELECT COUNT(*) FROM price_history
               WHERE recorded_date >= CURRENT_DATE - 1""",
        threshold=10, unit='건',
        hint='정상 하루 45~74건. 0에 가까우면 차단이거나 선택자가 바뀐 것이다',
        detail_sql="""SELECT recorded_date::text, COUNT(*)::text || '건'
                      FROM price_history WHERE recorded_date >= CURRENT_DATE - 4
                      GROUP BY 1 ORDER BY 1 DESC""",
    ),

    # ── 가격 ──
    Check(
        stage='price', label='가격 수집 신선도',
        sql="SELECT COALESCE(CURRENT_DATE - MAX(recorded_date), 999) FROM price_history",
        threshold=3, mode='max', unit='일 경과',
        hint='price_collector — 매일 새벽 2시. 차단되면 0건으로 끝난다',
    ),

    # ── 자사 데이터 완전성 (2026-09-29 발견: 수집기가 자사를 제외하고 있었음) ──
    Check(
        stage='ours', label='자사 가격 누락',
        sql="SELECT COUNT(*) FROM products WHERE is_competitor = false AND price IS NULL",
        threshold=10, mode='max', unit='개',
        hint='price_collector가 자사를 수집 대상에 포함하는지 확인',
    ),
    # ingredients_raw IS NULL 은 두 가지를 한 칸에 담는다.
    #   ① 아직 결론이 안 난 것      — ingredients_fetched_at IS NULL
    #   ② 결론이 '전성분 없음' 인 것 — 고시는 받았는데 전성분 항목이 없다
    #                                  (의약외품·기기·패치류. fetched_at 이 찍힌다)
    # ② 는 고장이 아니라 정상 종료다. 둘을 같이 세면 ② 가 쌓일수록 숫자가
    # 올라가고, 그걸 임계값을 올려서 덮게 된다 — threshold 15 는 ② 11개를
    # 삼키려고 부풀린 값이었다. 그 탓에 ① 이 5개 밀려 있는데도 '16개' 라는
    # 한 숫자에 가려, 2026-12-03 부터 한 달간 같은 실패만 반복되고 무엇이
    # 걸렸는지는 아무도 볼 수 없었다. ① 만 센다.
    #
    # ① 중에서도 갓 등록된 상품은 고시가 빈 채로 올라왔다가 며칠 뒤 채워진다.
    # 그 며칠까지 세면 신제품이 나올 때마다 헛울린다. 반대로 영영 안 채워지는
    # 것도 있는데, 수집기는 매일 다시 받아볼 뿐 혼자서는 해소하지 못한다.
    # 그래서 '몇 개냐' 가 아니라 '며칠째냐' 로 본다.
    Check(
        stage='ours', label='자사 전성분 장기 미수집 (14일 초과)',
        sql="""SELECT COUNT(*) FROM products
               WHERE is_competitor = false
                 AND ingredients_raw IS NULL
                 AND ingredients_fetched_at IS NULL
                 AND first_seen < CURRENT_DATE - 14""",
        threshold=0, mode='max', unit='개',
        hint='ingredient_collector — 고시가 빈 채로 한 달 가까이 방치된 것이다. '
             '올리브영이 고시를 안 올렸는지 상품 페이지에서 직접 확인하라',
        detail_sql="""SELECT left(goods_name, 44) || ' · '
                             || (CURRENT_DATE - first_seen)::text || '일째'
                      FROM products
                      WHERE is_competitor = false
                        AND ingredients_raw IS NULL
                        AND ingredients_fetched_at IS NULL
                        AND first_seen < CURRENT_DATE - 14
                      ORDER BY first_seen""",
    ),
    Check(
        stage='ours', label='자사 용량 누락',
        sql="SELECT COUNT(*) FROM products WHERE is_competitor = false AND volume IS NULL",
        threshold=15, mode='max', unit='개',
        hint='product_detail_collector — goods_name 정규식 추출',
    ),

    # ── AI 생성물 ──
    Check(
        stage='ai', label='일일 브리핑 신선도',
        sql="SELECT COALESCE(CURRENT_DATE - MAX(brief_date), 999) FROM daily_briefs",
        threshold=2, mode='max', unit='일 경과',
        hint='web/lib/ai.ts generateDailyBrief — OPENAI_API_KEY 또는 페이지 미방문',
    ),
    Check(
        stage='ai', label='경쟁사 키워드 분석 신선도',
        sql="SELECT COALESCE(CURRENT_DATE - MAX(week_start), 999) FROM competitor_insights",
        threshold=14, mode='max', unit='일 경과',
        hint='competitor_analysis_generator — 매주 월요일 실행',
    ),

    # ── 시간대 구멍 ──
    # 하루 합계만 보면 한 시간만 성공해도 통과한다. 실제로 2026-11-02 17시 ~
    # 11-03 12시 약 20시간이 비었는데 파수꾼은 "400행 ✅" 로 넘어갔다.
    # 순위는 시계열이라 놓친 시각은 영영 복구할 수 없다 — 시각 단위로 본다.
    Check(
        stage='rank', label='랭킹 시간대 구멍 (최근 12시간)',
        sql="""SELECT COUNT(DISTINCT (rank_date, rank_hour)) FROM market_rankings
               WHERE rank_date >= CURRENT_DATE - 1
                 AND (rank_date + (rank_hour || ' hours')::interval)
                     >= (now() AT TIME ZONE 'Asia/Seoul') - INTERVAL '12 hours'""",
        threshold=10, unit='개 시각',
        hint='매시간 1개씩 12개가 정상. 모자라면 그 시각 순위는 영구 유실이다',
        detail_sql="""SELECT rank_date || ' ' || rank_hour || '시 · ' || COUNT(*) || '행' AS x
                      FROM market_rankings
                      WHERE rank_date >= CURRENT_DATE - 1
                        AND (rank_date + (rank_hour || ' hours')::interval)
                            >= (now() AT TIME ZONE 'Asia/Seoul') - INTERVAL '12 hours'
                      GROUP BY rank_date, rank_hour ORDER BY rank_date DESC, rank_hour DESC""",
    ),
    Check(
        stage='rank', label='랭킹 마지막 수집 경과',
        sql="""SELECT COALESCE(ROUND(EXTRACT(EPOCH FROM ((now() AT TIME ZONE 'Asia/Seoul')
                 - MAX(rank_date + (rank_hour || ' hours')::interval))) / 3600)::int, 999)
               FROM market_rankings WHERE rank_date >= CURRENT_DATE - 2""",
        threshold=3, mode='max', unit='시간 경과',
        hint='매시 :10 에 돌아야 한다. 3시간 넘으면 수집기가 멈춘 것이다',
    ),

    # ── 쿠팡 (국내) ──
    # 수집기가 0건이어도 exit 0 이라 6월 이후 리뷰가 멈춘 걸 아무도 몰랐다.
    # 전체 점검(하루 1회)에서만 돌게 stage 를 따로 둔다 — 매시 울리면 소음이다.
    Check(
        stage='coupang', label='쿠팡 리뷰 신선도',
        sql="SELECT COALESCE(CURRENT_DATE - MAX(collected_at)::date, 999) FROM coupang.reviews",
        threshold=7, mode='max', unit='일 경과',
        hint='coupang_pipeline — "총 0개 상품 발견" 이면 차단이거나 셀렉터가 낡은 것',
    ),
    Check(
        stage='coupang', label='쿠팡 카테고리 순위 신선도',
        sql="SELECT COALESCE(CURRENT_DATE - MAX(rank_date), 999) FROM coupang.category_rankings",
        threshold=2, mode='max', unit='일 경과',
        hint='coupang_rank — 하루 4회',
    ),
    Check(
        stage='coupang', label='쿠팡 검색 순위 신선도',
        sql="SELECT COALESCE(CURRENT_DATE - MAX(rank_date), 999) FROM coupang.search_rankings",
        threshold=3, mode='max', unit='일 경과',
        hint='coupang_rank — 키워드별 검색 순위',
    ),
    # 가격·평점 스냅샷은 순위 수집에 얹혀 간다. 순위는 들어오는데 이쪽만 비면
    # 쿠팡이 페이지 구조를 바꿨다는 뜻이다(가격 파싱이나 플라이트 JSON).
    Check(
        stage='coupang', label='쿠팡 가격·평점 스냅샷',
        sql="""SELECT COUNT(*) FROM coupang.price_history
               WHERE recorded_date >= CURRENT_DATE - 1""",
        threshold=20, unit='개 상품',
        hint='coupang_rank 의 parse_price_area / build_rating_index — 페이지 구조 변경 의심',
    ),

    # ── 네이버 (국내) ──
    # 검색 순위·시장 점검은 뺐다. 네이버가 쇼핑 검색 API 를 닫아(404 SE05)
    # 되살릴 방법이 없는데, 매일 실패로 울리면 진짜 장애가 묻힌다.
    # 수집기도 트렌드만 받도록 정리했다. 자세한 내용은 naver_collector 주석 참고.
    Check(
        stage='naver', label='네이버 트렌드 신선도',
        sql="SELECT COALESCE(CURRENT_DATE - MAX(collected_at)::date, 999) FROM naver.trends",
        threshold=3, mode='max', unit='일 경과',
        hint='naver_collector — DataLab 쪽은 쇼핑 API 와 별개다',
    ),
]


# ── 신호등 등급 ──────────────────────────────────────────
#
# 왜 빨강과 노랑을 나누나 — 수집이 멈춘 날의 데이터는 영영 안 돌아온다.
# 지나간 시각의 랭킹은 소급 수집이 안 되고, 그날 올라온 리뷰도 뒤늦게는
# 다 못 받는다. 반대로 가공(이벤트 감지·AI 브리핑·분류·자사 완전성)은
# 멈춰도 다시 돌리면 그대로 복구된다. 둘을 같은 색으로 울리면 복구되는
# 쪽이 복구 안 되는 쪽을 묻어버린다.
RED, YELLOW, GREEN = 'red', 'yellow', 'green'

# '점검은 끝까지 돌았고 이상을 찾았다' 는 뜻의 종료 코드. 실행 오류(1)와
# 구별하려고 따로 둔다 — 위 docstring 참고. scripts/_common.ps1 의
# $OY_SELF_REPORT_CODE 와 같은 값이어야 한다.
SELF_REPORT_EXIT = 10

# 멈추면 영구 결손인 단계. 나머지(event·ours·ai·taxonomy)는 다시 돌리면 된다.
COLLECT_STAGES = {'rank', 'olivepick', 'review', 'price', 'coupang', 'naver'}

# 같은 rank 단계지만 '수집이 깨졌다'가 아니라 '우리 상품이 밀렸다'를 보는 점검.
# 이쪽이 걸렸을 때 파이프라인은 멀쩡하다. 빨강으로 올리면 진짜 수집 장애가
# 그 밑에 묻힌다 — 이 신호등은 수집기 상태를 보자고 만든 것이다.
SIGNAL_CHECKS = {'자사 랭킹 이탈', '자사 순위 급락'}

# 아직 기준을 넘지는 않았지만 바싹 붙은 것. threshold 는 '정상치의 절반'
# 수준으로 잡혀 있어서(위 주석), 거기서 20% 안으로 들어왔다는 건 평소의
# 6할이 이미 빠졌다는 뜻이다. 내일 빨개질 것을 오늘 노랑으로 보여 준다.
# 통과는 통과다 — 이 노랑은 신호등에만 쓰고, 파수꾼 경보는 울리지 않는다.
NEAR_MARGIN = 0.2


def _num(value: float):
    return int(value) if float(value) == int(value) else value


def _grade(c: Check, value: float) -> tuple[str, str]:
    """(색, 한 줄 설명). 점검 정의와 이미 구한 값만 본다 — 새 쿼리는 없다."""
    worst = YELLOW if c.label in SIGNAL_CHECKS else \
        (RED if c.stage in COLLECT_STAGES else YELLOW)
    if c.failed(value):
        # 차단(403/429)이면 숫자가 0 으로 떨어진다. '기준 미달' 과 '아예 안 들어왔다'
        # 는 대응이 다르다 — 전자는 임계값을 의심하고, 후자는 로그에서 차단을 찾는다.
        if c.mode == 'min' and value <= 0:
            return worst, '완전히 멈췄다 (0%s)' % c.unit
        sign = '미만' if c.mode == 'min' else '초과'
        return worst, '%s%s — 기준 %s%s %s' % (_num(value), c.unit,
                                               _num(c.threshold), c.unit, sign)
    # threshold 가 0 인 점검(이탈·급락 건수)은 근접이라는 게 없다.
    if c.threshold > 0:
        near = ((value < c.threshold * (1 + NEAR_MARGIN)) if c.mode == 'min'
                else (value > c.threshold * (1 - NEAR_MARGIN)))
        if near:
            return YELLOW, '%s%s — 기준(%s%s)에 근접' % (_num(value), c.unit,
                                                        _num(c.threshold), c.unit)
    return GREEN, '%s%s' % (_num(value), c.unit)


# ── Slack ────────────────────────────────────────────────

def _send_slack(text: str) -> None:
    url = os.getenv('SLACK_WEBHOOK_URL', '').strip()
    if not url:
        return
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps({'text': text}, ensure_ascii=False).encode('utf-8'),
            headers={'Content-Type': 'application/json; charset=utf-8'},
            method='POST',
        )
        urllib.request.urlopen(req, timeout=10)
    except Exception as e:
        print(f"  Slack 발송 실패: {e}", flush=True)


# ── 실행 ─────────────────────────────────────────────────

def _row(stage: str, label: str, color: str, note: str, ok: bool, text: str,
         value=None, unit: str = '', hint: str = '', detail=None) -> dict:
    """신호등 한 줄.

    ok 는 '기존 기준을 통과했나'(파수꾼 경보용), color 는 '얼마나 급한가'
    (신호등용)다. 둘은 다르다 — 통과했지만 기준에 근접한 점검은 ok=True 인
    채로 노랑이 된다. 이걸 하나로 섞으면 신호등을 켜는 순간 파수꾼이 매일
    울리게 된다.
    """
    return {'stage': stage, 'label': label, 'color': color, 'note': note,
            'ok': ok, 'text': text, 'value': value, 'unit': unit,
            'hint': hint, 'detail': detail or []}


def _check_taxonomy(conn) -> list[dict]:
    """분류 키워드 목록이 낡았는지 점검한다.

    하드코딩된 목록은 반드시 낡는다. 새 성분 트렌드나 마케팅 용어가 나오면
    조용히 미분류로 빠진다 (PDRN이 78회 등장하는데 목록에 없었던 것이 그 예).
    커버리지 하락과 미등록 빈출어를 감시해 목록을 갱신할 시점을 알린다.

    분류는 가공이다 — 목록을 고치고 다시 돌리면 그대로 복구된다. 그래서
    깨져도 노랑이다(_grade 와 같은 이유).
    """
    from collector.taxonomy import coverage, discover

    def row(label, ok, text, note):
        return _row('taxonomy', label, GREEN if ok else YELLOW, note, ok, text)

    with conn.cursor() as cur:
        cur.execute("""
            SELECT DISTINCT ON (goods_no) goods_name
            FROM market_rankings
            WHERE rank_date >= CURRENT_DATE - 30 AND goods_name IS NOT NULL
        """)
        market = [r['goods_name'] if isinstance(r, dict) else r[0] for r in cur.fetchall()]
        cur.execute("""
            SELECT goods_name FROM products
            WHERE is_competitor = false AND goods_name IS NOT NULL
        """)
        ours = [r['goods_name'] if isinstance(r, dict) else r[0] for r in cur.fetchall()]

    if not ours:
        return [row('분류 점검', False, '⚠️ 분류 점검 — 자사 상품이 없어 건너뜀',
                    '자사 상품이 없어 건너뜀')]

    out: list[dict] = []

    # 자사는 우리가 직접 아는 제품이므로 100%에 가까워야 한다
    ours_cov = coverage(ours, 'efficacy')
    if ours_cov < 90:
        out.append(row(
            '자사 효능 분류 커버리지', False,
            f"❌ 자사 효능 분류 커버리지: {ours_cov}% (기준 90% 미만)\n"
            f"     → 신제품 라인의 용어가 taxonomy.EFFICACY에 없다",
            f"{ours_cov}% — 기준 90% 미만"))
    else:
        out.append(row('자사 효능 분류 커버리지', True,
                       f"✅ 자사 효능 분류 커버리지: {ours_cov}%", f"{ours_cov}%"))

    # 시장은 헤어·바디·향수까지 섞여 있어 낮은 것이 정상. 급락만 본다.
    mkt_cov = coverage(market, 'efficacy')
    if mkt_cov < 35:
        out.append(row(
            '시장 효능 분류 커버리지', False,
            f"❌ 시장 효능 분류 커버리지: {mkt_cov}% (기준 35% 미만)\n"
            f"     → 시장 용어가 크게 바뀌었을 수 있다",
            f"{mkt_cov}% — 기준 35% 미만"))
    else:
        out.append(row('시장 효능 분류 커버리지', True,
                       f"✅ 시장 효능 분류 커버리지: {mkt_cov}%", f"{mkt_cov}%"))

    # 자주 나오는데 어느 축에도 안 걸리는 말 = 목록에 추가할 후보
    candidates = [c for c in discover(market, min_count=30) if c[2] == 'tag']
    if len(candidates) > 5:
        top = ', '.join(f"{t}({n}회)" for t, n, _ in candidates[:6])
        out.append(row(
            '미등록 빈출 포지셔닝어', False,
            f"❌ 미등록 빈출 포지셔닝어 {len(candidates)}개 (기준 5개 초과)\n"
            f"     → {top}\n"
            f"     → taxonomy.py에 추가할지 검토 필요",
            f"{len(candidates)}개 — 기준 5개 초과"))
    else:
        out.append(row('미등록 빈출 포지셔닝어', True,
                       f"✅ 미등록 빈출 포지셔닝어: {len(candidates)}개",
                       f"{len(candidates)}개"))

    return out


def run_checks(stage: str | None = None) -> list[dict]:
    """점검을 돌리고 신호등 행 목록을 돌려준다. 슬랙은 보내지 않는다.

    verify() 와 신호등이 둘 다 이걸 쓴다. 판정 기준이 두 벌이 되면 반드시
    어긋난다 — 신호등은 초록인데 파수꾼은 울리는 식으로.
    """
    targets = [c for c in CHECKS if stage is None or c.stage == stage]
    run_taxonomy = stage in (None, 'taxonomy')
    rows: list[dict] = []

    conn = get_conn()
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            for c in targets:
                try:
                    cur.execute(c.sql)
                    row = cur.fetchone()
                    value = float(list(row.values())[0] if isinstance(row, dict) else row[0])
                except Exception as e:
                    why = str(e).splitlines()[0][:80]
                    # 점검이 못 돌았으면 '이상 없음'이 아니라 '모른다'다.
                    # 모르는 것을 초록으로 두면 신호등이 거짓말을 한다.
                    rows.append(_row(c.stage, c.label, YELLOW,
                                     f"점검 쿼리 실패: {why}", False,
                                     f"⚠️ {c.label} — 점검 쿼리 실패: {why}",
                                     unit=c.unit, hint=c.hint))
                    continue

                color, note = _grade(c, value)
                num = _num(value)
                detail: list[str] = []
                if c.failed(value):
                    sign = '미만' if c.mode == 'min' else '초과'
                    msg = (f"❌ {c.label}: {num}{c.unit} "
                           f"(기준 {int(c.threshold)}{c.unit} {sign})\n     → {c.hint}")
                    # 숫자만 울리면 결국 DB 를 뒤져야 해서 아무도 안 본다.
                    # 무엇이 걸렸는지 한 줄씩 붙인다 (최대 8줄).
                    if c.detail_sql:
                        try:
                            cur.execute(c.detail_sql)
                            for r in cur.fetchall()[:8]:
                                vals = list(r.values()) if isinstance(r, dict) else list(r)
                                detail.append(" · ".join(str(v) for v in vals))
                                msg += "\n       · " + detail[-1]
                        except Exception as e:
                            msg += f"\n       (목록: {str(e).splitlines()[0][:40]})"
                    rows.append(_row(c.stage, c.label, color, note, False, msg,
                                     value=num, unit=c.unit, hint=c.hint, detail=detail))
                else:
                    rows.append(_row(c.stage, c.label, color, note, True,
                                     f"✅ {c.label}: {num}{c.unit}",
                                     value=num, unit=c.unit, hint=c.hint))

        if run_taxonomy:
            try:
                rows += _check_taxonomy(conn)
            except Exception as e:
                why = str(e).splitlines()[0][:80]
                rows.append(_row('taxonomy', '분류 점검', YELLOW,
                                 f"점검 실패: {why}", False,
                                 f"⚠️ 분류 점검 실패: {why}"))
    finally:
        conn.close()

    return rows


def verify(stage: str | None = None, notify: bool = True, quiet: bool = False) -> bool:
    """지정 단계(또는 전체)를 점검한다. 모두 통과하면 True.

    quiet=True면 실패가 있을 때만 Slack을 보낸다.
    """
    targets = [c for c in CHECKS if stage is None or c.stage == stage]
    run_taxonomy = stage in (None, 'taxonomy')
    if not targets and not run_taxonomy:
        print(f"'{stage}' 단계에 정의된 점검이 없습니다", flush=True)
        return True

    rows = run_checks(stage)
    # 경보는 '기존 기준을 넘었나'(ok)로만 가른다. 신호등의 노랑(기준 근접)은
    # 여기 들어오지 않는다 — 들어오면 파수꾼이 매일 울리게 된다.
    passed = [r['text'] for r in rows if r['ok']]
    failed = [r['text'] for r in rows if not r['ok']]

    scope = f"[{stage}] " if stage else ""
    print(f"\n=== 파수꾼 점검 {scope}— 통과 {len(passed)} / 실패 {len(failed)} ===", flush=True)
    for line in passed:
        print("  " + line, flush=True)
    for line in failed:
        print("  " + line, flush=True)

    if notify and failed and not (quiet and not failed):
        header = f"🚨 [OY] 데이터 파이프라인 이상 감지 {scope}({len(failed)}건)"
        _send_slack(header + "\n" + "=" * 20 + "\n" + "\n".join(failed))
    elif notify and not quiet and not failed:
        _send_slack(f"✅ [OY] 파수꾼 점검 {scope}— 전 항목 정상 ({len(passed)}건)")

    return not failed


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith('--')]
    quiet = '--quiet' in sys.argv
    no_notify = '--no-notify' in sys.argv
    stage = args[0] if args else None

    # 신호등용. 사람용 출력도 슬랙도 없이 판정 결과만 내보낸다.
    # 빨강이 있어도 0 으로 끝낸다 — 보고하는 게 일이지 실패한 게 아니다.
    if '--json' in sys.argv:
        # 돌리기로 한 점검 수를 같이 보낸다. 신호등이 '몇 건이 와야 정상인지'를
        # 자기 쪽에 숫자로 박아 두면 점검을 늘린 날 조용히 어긋난다. 출력이
        # 잘리거나 점검이 도중에 끊긴 회차를 이 수로 걸러 낸다.
        # 분류 점검은 결과 수가 상황에 따라 달라서(1~3) 빼고 센다 — 여기 숫자는
        # '최소 이만큼은 와야 한다' 는 하한이다.
        expected = len([c for c in CHECKS if stage is None or c.stage == stage])
        rows = run_checks(stage)
        counts = {RED: 0, YELLOW: 0, GREEN: 0}
        for r in rows:
            counts[r['color']] += 1
        # 콘솔 코드페이지에 맡기지 않는다. 기계가 읽는 출력이라 cp949 콘솔에서
        # 한글이 터지면 신호등이 통째로 못 돈다.
        out = json.dumps({'stage': stage, 'expected': expected,
                          'rows': rows, 'counts': counts},
                         ensure_ascii=False)
        sys.stdout.buffer.write(out.encode('utf-8') + b'\n')
        sys.stdout.buffer.flush()
        return 0

    ok = verify(stage=stage, notify=not no_notify, quiet=quiet)
    # 1 이 아니라 10 이다 — 위 docstring 참고. 여기까지 왔다는 건 점검이
    # 끝까지 돌았다는 뜻이고, 1 은 traceback 몫으로 비워 둔다.
    return 0 if ok else SELF_REPORT_EXIT


if __name__ == '__main__':
    sys.exit(main())
