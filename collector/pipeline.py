import os
import sys
import json
import requests
import urllib.request
import urllib.error
import time
import random
from datetime import datetime
from itertools import zip_longest
from dotenv import load_dotenv

# 흉내낼 브라우저 지문. 낡으면 차단당한다 — Cloudflare 가 지문 DB 를 갱신하기
# 때문에 '오래된 크롬 흉내'가 평범한 요청보다 오히려 더 수상해진다.
# 2026-10-22 실측 (리뷰 cursor API):
#   chrome120 403 · chrome124 403 · chrome131 403
#   chrome133a 200 · chrome136 200 · safari18_0 200 · firefox135 200
# chrome120 에 고정돼 있어서 리뷰 수집이 사흘간 403 으로 0건이었다. 수집기는
# 정상 종료했고 아무도 몰랐다. 그래서 하나로 고정하지 않고 차례로 바꿔 쓴다.
_IMPERSONATE_CHAIN = ["chrome136", "chrome133a", "firefox135", "safari18_0"]
_imp_idx = 0

try:
    from curl_cffi import requests as cf_requests
    _HAS_CF = True
except ImportError:
    cf_requests = requests
    _HAS_CF = False


def _impersonate() -> str:
    return _IMPERSONATE_CHAIN[_imp_idx % len(_IMPERSONATE_CHAIN)]


def rotate_impersonate() -> str:
    """지문이 막혔을 때 다음 것으로 바꾼다."""
    global _imp_idx
    _imp_idx += 1
    return _impersonate()


def _cf_post(url, **kwargs):
    if _HAS_CF:
        return cf_requests.post(url, impersonate=_impersonate(), **kwargs)
    return requests.post(url, **kwargs)


def _cf_get(url, **kwargs):
    if _HAS_CF:
        return cf_requests.get(url, impersonate=_impersonate(), **kwargs)
    return requests.get(url, **kwargs)


def cf_request_with_retries(method: str, url: str, max_retries: int = 5, backoff_base: float = 1.0, **kwargs):
    """요청에 대한 재시도/백오프 래퍼.
    - 429, 5xx 응답 및 일시적 네트워크 오류에 대해 재시도
    - 지수 백오프 + 랜덤 지터 적용
    """
    # 403 은 '지문이 막혔다'는 뜻이라 같은 조건으로 다시 때려야 소용없다.
    # 지문을 바꿔 끼운 뒤 재시도한다. 체인을 다 돌면 포기한다.
    retry_statuses = {429, 500, 502, 503, 504}
    blocked_statuses = {403}
    for attempt in range(1, max_retries + 1):
        try:
            if method.lower() == 'get':
                res = _cf_get(url, **kwargs)
            else:
                res = _cf_post(url, **kwargs)
        except Exception as e:
            if attempt == max_retries:
                raise
            sleep = backoff_base * (2 ** (attempt - 1)) + random.uniform(0, 0.5)
            print(f"    네트워크 오류, 재시도 {attempt}/{max_retries} 대기 {sleep:.1f}s: {e}")
            time.sleep(sleep)
            continue

        if res is None:
            if attempt == max_retries:
                return res
            sleep = backoff_base * (2 ** (attempt - 1)) + random.uniform(0, 0.5)
            print(f"    응답 없음, 재시도 {attempt}/{max_retries} 대기 {sleep:.1f}s")
            time.sleep(sleep)
            continue

        if res.status_code in blocked_statuses and _HAS_CF:
            if attempt == max_retries or attempt > len(_IMPERSONATE_CHAIN):
                return res
            nxt = rotate_impersonate()
            print(f"    HTTP 403 — 브라우저 지문을 {nxt} 로 바꿔 재시도 "
                  f"{attempt}/{max_retries}")
            time.sleep(1.0 + random.uniform(0, 0.5))
            continue

        if res.status_code in retry_statuses:
            if attempt == max_retries:
                return res
            sleep = backoff_base * (2 ** (attempt - 1)) + random.uniform(0, 0.5)
            print(f"    HTTP {res.status_code} 수신, 재시도 {attempt}/{max_retries} 대기 {sleep:.1f}s")
            time.sleep(sleep)
            continue

        return res

    return None

load_dotenv()
sys.path.append(os.path.dirname(os.path.dirname(__file__)))

from db.schema import init_db, upsert_products, insert_review, get_existing_review_ids, get_all_products, get_conn, snapshot_insights

BRAND_CODE = os.environ.get("BRAND_CODE", "A001854")


def revalidate_vercel():
    app_url = os.getenv('APP_URL', '').rstrip('/')
    if not app_url:
        return
    secret = os.getenv('REVALIDATE_SECRET', '')
    payload = json.dumps({'secret': secret}).encode() if secret else b'{}'
    try:
        req = urllib.request.Request(
            f'{app_url}/api/revalidate',
            data=payload,
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        # 라우트가 캐시 비우기 뒤에 AI 3개를 돌린다(maxDuration 60초).
        # 10초로 두면 실제로는 성공했는데 매번 timeout으로 찍혀서
        # 진짜 장애와 구분이 안 된다. 실측 13초, 서버 상한에 맞춰 70초로 둔다.
        urllib.request.urlopen(req, timeout=70)
        print('  Vercel 캐시 초기화 완료')
    except urllib.error.HTTPError as e:
        hint = ' (REVALIDATE_SECRET 불일치 — 버셀 환경변수 확인)' if e.code == 401 else ''
        print(f'  Vercel 캐시 초기화 실패: HTTP {e.code}{hint}')
    except Exception as e:
        print(f'  Vercel 캐시 초기화 실패: {e}')

HEADERS_WEB = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36",
    "Referer": "https://www.oliveyoung.co.kr/",
    "Accept-Language": "ko-KR,ko;q=0.9",
}
HEADERS_API = {
    **HEADERS_WEB,
    "Content-Type": "application/json",
    "Origin": "https://www.oliveyoung.co.kr",
    "Accept": "application/json, text/plain, */*",
}


class BrandFeedBlocked(RuntimeError):
    """브랜드관 상품 목록을 받지 못했다.

    '상품이 0개다' 와 '못 받았다' 를 빈 리스트 하나로 뭉뚱그리면 안 된다.
    전자는 있을 수 없는 일이고 후자는 차단이다. 섞으면 조용히 넘어간다.
    """


def _as_float(tag) -> float | None:
    if not tag:
        return None
    try:
        return float(tag.text.strip())
    except ValueError:
        return None


def fetch_brand_products_requests(brand_code: str) -> list[dict]:
    """브랜드관 상품 목록 수집.

    이름에 requests 가 남아 있지만 실제로는 리뷰 수집과 같은 경로
    (cf_request_with_retries) 를 탄다. 맨 requests 로는 403 이다.

    2026-05-07 ~ 2026-12-01, 이 함수만 맨 requests 를 써서 7개월간 403 이었다.
    그런데 403 이면 호출부가 DB 기존 목록으로 조용히 폴백해 exit 0 으로 끝났다.
    리뷰는 그 46개 안에서 계속 들어왔으므로 파수꾼의 '신선도'·'수집량' 점검도
    전부 통과했다. 그동안 올리브영에 올라온 신제품 11종은 한 건도 안 모았다.

    그래서 두 가지를 바꿨다.
      - 요청을 리뷰와 같은 경로로 보낸다 (403 이면 지문을 바꿔 재시도한다).
      - 못 받으면 예외를 던진다. 호출부가 '못 받았다' 를 알고 비0 으로 끝낸다.
    """
    from bs4 import BeautifulSoup

    url = "https://www.oliveyoung.co.kr/store/display/getBrandShopDetailGoodsPagingAjax.do"
    products: list[dict] = []
    page = 1

    while True:
        params = {
            "onlBrndCd": brand_code,
            "pageIdx": page,
            "dispCatNo": "900000202410007",
            "fltDispCatNo": "",
            "prdSort": "rank",
            "rowsPerPage": 24,
            "trackingCd": "",
        }
        res = cf_request_with_retries("GET", url, max_retries=4, params=params,
                                      headers=HEADERS_WEB, timeout=15)

        if res is None:
            raise BrandFeedBlocked(f"브랜드 페이지 {page} 무응답")
        if res.status_code != 200:
            raise BrandFeedBlocked(f"브랜드 페이지 {page} HTTP {res.status_code}")

        soup = BeautifulSoup(res.content, "html.parser")
        items = soup.select("li[data-goods-idx]")
        if not items:
            # 1페이지부터 비면 선택자가 낡은 것이다. 브랜드관 상품이 0개일 리 없다.
            if page == 1:
                raise BrandFeedBlocked("브랜드 페이지 1 에 상품이 없다 — 선택자가 바뀐 듯하다")
            break

        for item in items:
            # BeautifulSoup 은 속성 이름을 소문자로 바꾼다. 원래 코드가 쓰던
            # a_tag["data-ref-goodsNo"] 는 KeyError 다 — 403 을 고쳐도 여기서 죽었다.
            # CSS 선택자는 대소문자를 안 가려서 통과하고, 다음 줄에서 터진다.
            a_tag = item.select_one("a[data-ref-goodsno]")
            if not a_tag:
                continue
            goods_no = a_tag.attrs.get("data-ref-goodsno") or a_tag.attrs.get("data-ref-goodsNo")
            if not goods_no:
                continue
            name_tag = item.select_one(".prod-name")
            count_tag = item.select_one(".num")
            products.append({
                "goods_no": goods_no,
                "goods_name": name_tag.text.strip() if name_tag else "",
                "rating": _as_float(item.select_one(".point")),
                "review_count": count_tag.text.strip().strip("()") if count_tag else "0",
            })

        print(f"  브랜드 페이지 {page}: {len(items)}개")
        page += 1
        time.sleep(random.uniform(1.0, 2.0))
        if len(items) < 24:
            break

    if not products:
        raise BrandFeedBlocked("페이지는 받았는데 상품을 하나도 못 읽었다")

    return products


# 직전 fetch_new_review_ids 가 3개 정렬 '전부' 429/5xx/무응답으로 끝났는가.
#
# 반환값으로 돌려주면 시그니처가 바뀌어 competitor_pipeline.py 가 깨진다
# (fetch_new_review_ids 는 거기서도 쓴다). 그래서 모듈 전역으로 둔다.
#
# 왜 필요한가: 지금은 '신규 리뷰가 없다'와 '사이트가 나를 막았다'가 둘 다
# 빈 리스트로 돌아와 구분이 안 됐다. 그래서 수집기는 차단당한 줄 모르고
# 상품 46개를 끝까지 하나씩 갈아넣었다 — 상품당 3정렬 × 4재시도 ≈ 48초,
# 46개면 약 37분. 제한이 36분이라 429 가 시작되면 타임아웃이 산수적으로 확정이다
# (실측: 로그 31일 중 22일에 최소 1회 강제 종료).
_LAST_FETCH_BLOCKED = False

# '차단으로 칠' 상태 코드. cf_request_with_retries 가 재시도를 다 쓴 뒤에도
# 이 코드가 남아 있으면 일시적 흔들림이 아니라 막힌 것이다.
retry_statuses_for_block = {429, 500, 502, 503, 504}

# 연속 몇 개 상품이 전멸하면 그 run 을 접을 것인가.
# 상품 하나가 전멸하는 데 약 48초가 드니 3개 = 약 2.5분이다. 1~2개는 일시적
# 흔들림일 수 있어 통과시키고, 3개 연속이면 사이트가 막은 것으로 본다.
MAX_BLOCKED_STREAK = 3


def fetch_new_review_ids(goods_no: str, existing_ids: set, size: int = 50) -> list[int]:
    """cursor 엔드포인트로 신규 리뷰 ID 수집.
    - USEFUL_SCORE_DESC + RATING_DESC + RATING_ASC 3개 정렬로 수집
    - 각 정렬당 최대 500개, 3개 합산 최대 ~1,300개 고유 리뷰
    - RATING_DESC/ASC는 서로 겹침 0, USEFUL과도 ~70% 비겹침

    반환 순서는 3개 정렬을 번갈아 섞은 것이다. 예전엔 정렬별로 통째로
    이어붙였는데, 호출하는 쪽이 앞에서 잘라 쓰면(competitor_pipeline 의
    new_ids[:remaining]) 맨 뒤의 RATING_ASC 가 매번 통째로 잘려 나갔다.
    낮은 평점을 보려고 일부러 그 정렬을 넣어 놓고, 가져온 걸 버리고 있었다.
    실제로 500개를 꽉 채운 상품 82개에서 1~2점 리뷰가 3.9%(상품당 20개)뿐이었다.
    번갈아 섞으면 몇 개를 자르든 세 정렬이 고르게 남는다.

    부수효과: 3개 정렬이 전부 429/5xx/무응답이면 _LAST_FETCH_BLOCKED 를 True 로 둔다.
    """
    global _LAST_FETCH_BLOCKED
    url = "https://m.oliveyoung.co.kr/review/api/v2/reviews/cursor"
    sort_types = ["USEFUL_SCORE_DESC", "RATING_DESC", "RATING_ASC"]
    seen_this_run = set()
    by_sort = {st: [] for st in sort_types}
    blocked_sorts = 0

    for sort_type in sort_types:
        cursor_id = None
        cursor_score = None
        cursor_count = None
        page = 0

        while True:
            payload = {
                "goodsNumber": goods_no,
                "page": page,
                "size": size,
                "sortType": sort_type,
                "reviewType": "ALL",
            }
            if cursor_id is not None:
                payload["cursorId"] = cursor_id
                payload["cursorScore"] = cursor_score
                payload["cursorCount"] = cursor_count

            try:
                res = cf_request_with_retries('post', url, json=payload, headers=HEADERS_API, timeout=15)
            except Exception as e:
                print(f"    요청 오류: {e}")
                break

            if res is None:
                print(f"    cursor API 응답 없음 ({sort_type}) -스킵")
                # 재시도를 다 쓰고도 응답이 없었다 = 사이트가 우리를 안 받아준다
                if page == 0:
                    blocked_sorts += 1
                break

            if res.status_code != 200:
                print(f"    cursor API {res.status_code} ({sort_type}) -스킵")
                # 429(과도한 요청)은 이미 재시도 로직으로 다뤄졌으므로 여기서는 건너뜀
                # 단, 첫 페이지부터 막혔으면 '이 정렬은 전멸'로 센다. 이미 몇 페이지
                # 받아온 뒤 끊긴 건 부분 성공이라 차단으로 치지 않는다.
                if page == 0 and res.status_code in retry_statuses_for_block:
                    blocked_sorts += 1
                break

            body = res.json()
            data = body.get("data") or {}
            reviews = data.get("goodsReviewList") or []
            has_next = data.get("hasNext", False)

            if not reviews:
                break

            for r in reviews:
                rid = r["reviewId"]
                if rid not in existing_ids and rid not in seen_this_run:
                    by_sort[sort_type].append(rid)
                    seen_this_run.add(rid)

            cursor_id = data.get("nextCursorId")
            cursor_score = data.get("nextCursorScore")
            cursor_count = data.get("nextCursorCount")

            if not has_next:
                break

            page += 1
            time.sleep(random.uniform(0.5, 1.0))

        time.sleep(random.uniform(1.0, 1.5))

    _LAST_FETCH_BLOCKED = (blocked_sorts == len(sort_types))

    # 정렬을 번갈아 하나씩 꺼낸다. 앞에서 n 개를 자르면 세 정렬이 n/3 씩 남는다.
    # 다 쓰는 호출자(pipeline.run, backfill)에게는 순서만 바뀌고 집합은 같다.
    new_ids = []
    for tup in zip_longest(*(by_sort[st] for st in sort_types)):
        new_ids.extend(rid for rid in tup if rid is not None)
    return new_ids


def fetch_review_detail(review_id: int, retries: int = 3) -> dict | None:
    try:
        res = cf_request_with_retries('get', f"https://m.oliveyoung.co.kr/review/api/v2/reviews/{review_id}",
                                      headers=HEADERS_API, timeout=15, max_retries=3, backoff_base=1.0)
    except Exception as e:
        print(f"    리뷰 {review_id} 요청 중 예외: {e}")
        return None

    if not res or res.status_code != 200:
        return None
    try:
        return res.json().get("data")
    except Exception:
        return None


def run():
    print(f"=== 올리브영 리뷰 수집 시작 ({datetime.now().strftime('%Y-%m-%d %H:%M')}) ===\n")

    conn = get_conn()
    conn.autocommit = True
    try:
        init_db(conn=conn)

        # 1단계: 브랜드 상품 목록
        print("[1/3] 브랜드 상품 목록 수집 중...")
        feed_error = ""
        try:
            products = fetch_brand_products_requests(BRAND_CODE)
            upsert_products(products, conn=conn)
            print(f"  → {len(products)}개 상품 업서트 완료")
        except BrandFeedBlocked as e:
            # 목록을 못 받았어도 리뷰 수집은 돌린다 — 아는 상품만이라도 모으는 게 낫다.
            # 다만 이 run 은 성공이 아니다. 신제품이 통째로 빠진 채로 끝나기 때문이다.
            feed_error = str(e)
            products = get_all_products(conn=conn)
            print(f"  [경고] 브랜드관 목록을 못 받았다: {feed_error}")
            print(f"  DB 기존 {len(products)}개로 진행한다 — 새로 올라온 상품은 이 run 에서 안 잡힌다.")

        # 2단계: 신규 리뷰만 수집
        existing_ids = get_existing_review_ids(conn=conn)
        print(f"\n[2/3] 리뷰 수집 시작 (기존 {len(existing_ids)}개 스킵)\n")
        total_new = 0      # DB 에 실제로 들어간 행 수
        total_dup = 0      # 고유 인덱스에 걸려 버려진 수
        blocked_streak = 0
        blocked_abort = False

        for i, product in enumerate(products):
            goods_no = product["goods_no"]
            name = product["goods_name"][:30] if product["goods_name"] else goods_no
            new_ids = fetch_new_review_ids(goods_no, existing_ids)

            if _LAST_FETCH_BLOCKED:
                blocked_streak += 1
                if blocked_streak >= MAX_BLOCKED_STREAK:
                    print(f"\n  [중단] 연속 {blocked_streak}개 상품이 3개 정렬 모두 "
                          f"429/무응답 — 올리브영이 요청을 막고 있다.")
                    print(f"  {i+1}/{len(products)} 에서 접는다. "
                          f"남은 상품은 다음 run 이 이어받는다.")
                    blocked_abort = True
                    break
            else:
                blocked_streak = 0

            if not new_ids:
                continue

            print(f"  ({i+1}/{len(products)}) {name} -신규 {len(new_ids)}개")
            for review_id in new_ids:
                detail = fetch_review_detail(review_id)
                if detail:
                    if insert_review(detail, goods_no, conn=conn):
                        total_new += 1
                    else:
                        total_dup += 1
                    # 적재되지 않았어도(내용 중복) 본 ID 는 기억해 둔다.
                    # 안 그러면 매 run 마다 같은 리뷰를 다시 받아온다.
                    existing_ids.add(review_id)
                time.sleep(random.uniform(0.5, 1.0))

            time.sleep(random.uniform(1.5, 2.5))

        # total_new 는 '시도한 수'가 아니라 '실제로 들어간 행 수'다.
        # 중복으로 버려진 수를 같이 찍어야 로그만 보고도 어긋남을 알 수 있다.
        dup_note = f" (내용 중복 {total_dup}개 제외)" if total_dup else ""
        print(f"\n[3/3] 완료 -신규 {total_new}개 저장{dup_note}")
        print("  → 인사이트 스냅샷 저장 중...")
        snapshot_insights(total_new, conn=conn)
        print("  → 스냅샷 저장 완료")
        revalidate_vercel()

        # 차단으로 접었으면 성공이 아니다. 비0 으로 끝내야 _common.ps1 이
        # 실패로 잡고 슬랙에 '왜' 가 담긴 줄을 보낸다. 36분 타임아웃 메시지보다
        # 쓸모 있다.
        if blocked_abort:
            return 7
        # 리뷰는 들어왔지만 대상 목록이 안 갱신됐다. 이걸 0 으로 끝내면
        # 2026-05 부터 7개월간 그랬던 것처럼 아무도 모르게 굳는다.
        if feed_error:
            print(f"\n[실패] 상품 목록을 갱신하지 못했다 — {feed_error}")
            return 8
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(run() or 0)
