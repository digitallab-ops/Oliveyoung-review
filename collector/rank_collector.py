import json
import os
import sys
import time
import random
import re
import urllib.request
from datetime import date, datetime, timezone, timedelta

try:
    from curl_cffi import requests as cf_requests
    _IMPERSONATE = "chrome131"
except ImportError:
    import requests as cf_requests
    _IMPERSONATE = None

from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv()
sys.path.append(os.path.dirname(os.path.dirname(__file__)))

from db.schema import get_conn, init_db, upsert_competitor_products
from collector.naming import dedupe_brand

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Referer': 'https://www.oliveyoung.co.kr/store/main/getBestList.do',
    'Accept-Language': 'ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7',
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
    'Accept-Encoding': 'gzip, deflate, br',
    'sec-ch-ua': '"Google Chrome";v="131", "Chromium";v="131", "Not_A Brand";v="24"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"Windows"',
    'sec-fetch-dest': 'document',
    'sec-fetch-mode': 'navigate',
    'sec-fetch-site': 'same-origin',
    'sec-fetch-user': '?1',
    'upgrade-insecure-requests': '1',
}

CATEGORIES = [
    ('전체',         '900000100100001', None),
    ('스킨케어',     '900000100100001', '10000010001'),
    ('마스크팩',     '900000100100001', '10000010009'),
    ('클렌징',       '900000100100001', '10000010010'),
    ('선케어',       '900000100100001', '10000010011'),
    ('더모 코스메틱','900000100100001', '10000010008'),
    ('바디케어',     '900000100100001', '10000010003'),
    # 맨즈에딧은 2026-09-16경 필터 코드가 10000010007 -> 10000060002 로 바뀌었다.
    # 베스트 페이지에서 data-ref-dispCatNo 속성으로 노출된다.
    ('맨즈에딧',     '900000100100001', '10000060002'),
]

ROWS_PER_PAGE = 100


def revalidate_vercel():
    app_url = os.getenv('APP_URL', '').rstrip('/')
    if not app_url:
        return
    # 시크릿 없이 부르면 라우트가 401 로 거절한다. pipeline.py 만 보내고 있어서
    # 나머지 수집기의 캐시 무효화가 전부 실패하고 있었다(오늘 하루 401 16건).
    # 매시간 도는 rank_collector 가 여기 포함돼 AI 요약 캐시도 안 채워졌다.
    secret = os.getenv('REVALIDATE_SECRET', '')
    # purge=False: 캐시는 지우지 않고 AI 요약 워밍업만 시킨다.
    # 이건 매시간 도는 수집기다. 캐시를 지우면 그 뒤 첫 방문자가 콜드 렌더를
    # 통째로 맞는다(실측 DB 작업만 17초). 화면은 revalidate=300 이라 지우지
    # 않아도 5분 안에 새 순위를 보여준다. 하루 4회 도는 pipeline 과
    # promo_collector 는 기존대로 지운다 — 거기는 변화 폭이 크다.
    body = {'purge': False}
    if secret:
        body['secret'] = secret
    payload = json.dumps(body).encode()
    try:
        req = urllib.request.Request(
            f'{app_url}/api/revalidate',
            data=payload,
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        # 라우트가 캐시 비우기 뒤에 AI 3개를 돌린다(maxDuration 60초).
        # 10초로 두면 실제로는 성공했는데 매번 timeout 으로 찍혀
        # 진짜 장애와 구분이 안 된다. 서버 상한에 맞춰 70초로 둔다.
        urllib.request.urlopen(req, timeout=70)
        print('  Vercel 캐시 초기화 완료')
    except Exception as e:
        print(f'  Vercel 캐시 초기화 실패: {e}')


def _is_unchanged(cur, cat_name: str, ranking: list[dict]) -> bool:
    """직전 저장 스냅샷과 비교해 랭킹 변화 없으면 True"""
    cur.execute("""
        SELECT goods_no FROM market_rankings
        WHERE category_name = %s
          AND (rank_date, rank_hour) = (
              SELECT rank_date, rank_hour FROM market_rankings
              WHERE category_name = %s
              ORDER BY rank_date DESC, rank_hour DESC
              LIMIT 1
          )
        ORDER BY rank_position
    """, (cat_name, cat_name))
    prev = [r['goods_no'] for r in cur.fetchall()]
    curr = [item['goods_no'] for item in ranking]
    return prev == curr


_session_cookies: dict = {}


def _save_ranking(conn, cur, rank_date, rank_hour, cat_name: str, ranking: list[dict], our_goods: set) -> int:
    """랭킹 저장 공통 로직. 저장한 항목 수 반환."""
    hits = [(i + 1, item) for i, item in enumerate(ranking) if item['goods_no'] in our_goods]

    with conn.cursor() as c:
        if _is_unchanged(c, cat_name, ranking):
            # 전체 순위 변화 없어도 자사 상품 위치는 기록 (타임라인 연속성 보장)
            if hits:
                for rank, item in hits:
                    c.execute("""
                        INSERT INTO market_rankings (rank_date, rank_hour, category_name, rank_position, goods_no, goods_name)
                        VALUES (%s, %s, %s, %s, %s, %s)
                        ON CONFLICT (rank_date, rank_hour, category_name, rank_position)
                        DO UPDATE SET goods_no = EXCLUDED.goods_no, goods_name = EXCLUDED.goods_name
                    """, (rank_date, rank_hour, cat_name, rank, item['goods_no'], item['name']))
                print(f"  변화 없음 — 자사 {len(hits)}개 위치만 저장: " +
                      ", ".join(f"{r}위 {it['goods_no']}" for r, it in hits))
            else:
                print(f"  변화 없음 — 저장 스킵")
            return 0

        price_updates = 0
        for rank, item in enumerate(ranking, 1):
            c.execute("""
                INSERT INTO market_rankings (rank_date, rank_hour, category_name, rank_position, goods_no, goods_name)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON CONFLICT (rank_date, rank_hour, category_name, rank_position)
                DO UPDATE SET goods_no = EXCLUDED.goods_no, goods_name = EXCLUDED.goods_name
            """, (rank_date, rank_hour, cat_name, rank, item['goods_no'], item['name']))

            # 랭킹 페이지에서 파싱된 가격 → products 테이블 업데이트 (NULL인 경우만 덮어쓰지 않음)
            if item.get('price'):
                c.execute("""
                    UPDATE products
                    SET price = %s, detail_fetched_at = COALESCE(detail_fetched_at, CURRENT_DATE)
                    WHERE goods_no = %s AND (price IS NULL OR price != %s)
                """, (item['price'], item['goods_no'], item['price']))
                if c.rowcount > 0:
                    price_updates += 1

        for rank, item in hits:
            c.execute("""
                INSERT INTO product_rankings (rank_date, goods_no, category_name, rank_position)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (rank_date, goods_no, category_name)
                DO UPDATE SET rank_position = EXCLUDED.rank_position
            """, (rank_date, item['goods_no'], cat_name, rank))

    print(f"  전체 {len(ranking)}개 저장 (가격 {price_updates}개 업데이트)", end='')
    if hits:
        print(f"  |  자사: " + ", ".join(f"{r}위 {it['goods_no']}" for r, it in hits))
    else:
        print(f"  (자사 Top {ROWS_PER_PAGE} 없음)")
    return len(ranking)


def warm_session():
    """올리브영 메인 → 베스트 페이지 순으로 방문해 세션 쿠키 확보"""
    global _session_cookies
    try:
        main_headers = {**HEADERS, 'Referer': 'https://www.google.com/'}
        kwargs = dict(headers=main_headers, timeout=15)
        if _IMPERSONATE:
            r = cf_requests.get('https://www.oliveyoung.co.kr/',
                                impersonate=_IMPERSONATE, **kwargs)
        else:
            r = cf_requests.get('https://www.oliveyoung.co.kr/', **kwargs)
        if hasattr(r, 'cookies'):
            _session_cookies = dict(r.cookies)
        time.sleep(random.uniform(4, 8))

        # 베스트 목록 페이지도 한 번 방문
        best_headers = {**HEADERS, 'Referer': 'https://www.oliveyoung.co.kr/'}
        kwargs2 = dict(headers=best_headers, cookies=_session_cookies or None, timeout=15)
        if _IMPERSONATE:
            r2 = cf_requests.get('https://www.oliveyoung.co.kr/store/main/getBestList.do',
                                 impersonate=_IMPERSONATE, **kwargs2)
        else:
            r2 = cf_requests.get('https://www.oliveyoung.co.kr/store/main/getBestList.do', **kwargs2)
        if hasattr(r2, 'cookies'):
            _session_cookies.update(dict(r2.cookies))

        print(f"  세션 워밍업 완료 (쿠키 {len(_session_cookies)}개)")
        time.sleep(random.uniform(5, 10))
    except Exception as e:
        print(f"  세션 워밍업 실패 (무시): {e}")


def fetch_ranking(disp_cat: str, flt_cat: str | None) -> list[dict]:
    """카테고리 베스트 페이지에서 {goods_no, name} 순위 리스트 반환 (403 시 재시도 4회)"""
    params = {'dispCatNo': disp_cat, 'pageIdx': 1, 'rowsPerPage': ROWS_PER_PAGE}
    if flt_cat:
        params['fltDispCatNo'] = flt_cat

    # 즉각 1회 재시도 (짧은 대기) — 긴 대기는 run()의 post-run 재시도에서 처리
    retry_waits = [0, random.uniform(15, 25)]
    last_err = None

    for attempt in range(2):
        if attempt > 0:
            wait = retry_waits[attempt]
            print(f"    → {wait:.0f}초 대기 후 즉각 재시도...")

            time.sleep(wait)

        try:
            kwargs = dict(
                params=params,
                headers=HEADERS,
                cookies=_session_cookies if _session_cookies else None,
                timeout=25,
            )
            if _IMPERSONATE:
                r = cf_requests.get('https://www.oliveyoung.co.kr/store/main/getBestList.do',
                                    impersonate=_IMPERSONATE, **kwargs)
            else:
                r = cf_requests.get('https://www.oliveyoung.co.kr/store/main/getBestList.do', **kwargs)

            if r.status_code == 403:
                last_err = ValueError(f"HTTP 403 (시도 {attempt+1}/4)")
                continue
            if r.status_code != 200:
                raise ValueError(f"HTTP {r.status_code}")
            if len(r.text) < 1000:
                raise ValueError(f"응답이 너무 짧음 ({len(r.text)}bytes) — 차단 의심")

            soup = BeautifulSoup(r.text, 'html.parser')
            seen = set()
            results = []
            for item in soup.select('.prd_info'):
                parent = item.find_parent('li')
                link = (parent or item).select_one('a[href*="goodsNo"]')
                if not link:
                    continue
                m = re.search(r'goodsNo=([A-Z0-9]+)', link.get('href', ''))
                if not m or m.group(1) in seen:
                    continue
                goods_no = m.group(1)
                seen.add(goods_no)
                name_el = item.select_one('.tx_name, .prd_name, strong.tx_name, .name')
                name = dedupe_brand(name_el.get_text(strip=True) if name_el else '')

                # 소비자가 추출 (원가 우선 → 판매가 fallback)
                price = None
                price_el = item.select_one('.prd_price, [class*="price"]')
                if price_el:
                    # 할인 전 원가 (del 또는 tx_del)
                    before_el = price_el.select_one('del, .tx_del, [class*="before"]')
                    sale_el   = price_el.select_one('strong.tx_num, .tx_num:not(.tx_del), [class*="sale"]')
                    target_el = before_el or sale_el
                    if target_el:
                        pm = re.search(r'[\d,]+', target_el.get_text(strip=True).replace(' ', ''))
                        if pm:
                            v = int(pm.group().replace(',', ''))
                            if 1000 <= v <= 500000:
                                price = v

                results.append({'goods_no': goods_no, 'name': name, 'price': price})
            return results
        except ValueError:
            raise
        except Exception as e:
            last_err = e

    raise last_err or ValueError("2회 시도 실패")


def _seed_top_competitors(conn, our_goods: set, top_n: int = 5):
    """카테고리별 상위 N개 비자사 상품을 products 테이블에 경쟁사로 등록"""
    target_cats = ('선케어', '더모 코스메틱', '스킨케어')
    with conn.cursor() as cur:
        cur.execute("""
            SELECT DISTINCT ON (category_name, rank_position)
                   goods_no, goods_name, category_name, rank_position
            FROM market_rankings
            WHERE rank_date = CURRENT_DATE
              AND category_name = ANY(%s)
            ORDER BY category_name, rank_position
        """, (list(target_cats),))
        rows = cur.fetchall()

    seen: set[str] = set()
    candidates: list[dict] = []
    cat_count: dict[str, int] = {}
    for r in rows:
        if r['goods_no'] in our_goods:
            continue
        cat = r['category_name']
        if cat_count.get(cat, 0) >= top_n:
            continue
        if r['goods_no'] not in seen:
            seen.add(r['goods_no'])
            candidates.append({'goods_no': r['goods_no'], 'goods_name': r['goods_name']})
        cat_count[cat] = cat_count.get(cat, 0) + 1

    if candidates:
        upsert_competitor_products(candidates, conn=conn)
        print(f"  경쟁사 시딩: {len(candidates)}개 등록/확인 완료")


def run():
    KST = timezone(timedelta(hours=9))
    now_kst = datetime.now(KST)
    rank_hour = now_kst.hour
    rank_date = now_kst.date()
    print(f"=== 올리브영 카테고리 랭킹 수집 ({rank_date} {rank_hour:02d}시 KST) ===")

    conn = get_conn()
    conn.autocommit = True

    try:
        init_db(conn=conn)

        with conn.cursor() as cur:
            cur.execute('SELECT goods_no FROM products')
            our_goods = {r['goods_no'] for r in cur.fetchall()}

        print(f"자사 상품 {len(our_goods)}개 기준으로 랭킹 탐색\n")

        total_saved = 0
        failed_cats: list[tuple[str, str, str | None]] = []

        warm_session()

        for cat_name, disp, flt in CATEGORIES:
            print(f"[{cat_name}] 수집 중...")
            try:
                ranking = fetch_ranking(disp, flt)
                saved = _save_ranking(conn, cur=None, rank_date=rank_date, rank_hour=rank_hour,
                                      cat_name=cat_name, ranking=ranking, our_goods=our_goods)
                total_saved += saved
            except Exception as e:
                print(f"  오류: {e}")
                failed_cats.append((cat_name, disp, flt))

            time.sleep(random.uniform(15, 25))

        # 실패한 카테고리 한 번 더 시도
        if failed_cats:
            print(f"\n[재시도] 실패한 {len(failed_cats)}개 카테고리 재수집 시작...")
            time.sleep(random.uniform(60, 90))
            warm_session()
            for cat_name, disp, flt in failed_cats:
                print(f"[{cat_name}] 재시도 중...")
                try:
                    ranking = fetch_ranking(disp, flt)
                    saved = _save_ranking(conn, cur=None, rank_date=rank_date, rank_hour=rank_hour,
                                          cat_name=cat_name, ranking=ranking, our_goods=our_goods)
                    total_saved += saved
                except Exception as e:
                    print(f"  재시도 실패: {e}")
                time.sleep(random.uniform(20, 35))

        print(f"\n=== 완료 - {total_saved}개 시장 순위 저장 ===")

        # 상위 경쟁사 자동 시딩 (카테고리별 top 5 비자사 상품)
        _seed_top_competitors(conn, our_goods)

        revalidate_vercel()

    finally:
        conn.close()


if __name__ == "__main__":
    run()
