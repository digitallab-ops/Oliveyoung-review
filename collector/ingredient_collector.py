"""
올리브영 전성분 수집기
- getGoodsArtcAjax 엔드포인트에서 "화장품법에 따라 기재해야 하는 모든 성분" 파싱
- products 테이블의 ingredients_raw / ingredients_fetched_at 컬럼 저장
- 실행: python -m collector.ingredient_collector
        python -m collector.ingredient_collector --force   # 이미 수집된 것도 재수집
"""
import os, sys, re, time, random, argparse
from datetime import date
from dotenv import load_dotenv

load_dotenv()
sys.path.append(os.path.dirname(os.path.dirname(__file__)))

try:
    from curl_cffi import requests as cf_requests
    _IMPERSONATE = "chrome131"
except ImportError:
    import requests as cf_requests
    _IMPERSONATE = None

from db.schema import get_conn, init_db
# 리뷰 수집이 쓰는 재시도·지문교체 경로를 같이 쓴다. 고정 지문 단발 요청은 403 이다.
from collector.pipeline import cf_request_with_retries

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36',
    'Accept-Language': 'ko-KR,ko;q=0.9',
    'Referer': 'https://www.oliveyoung.co.kr/store/main/getBestList.do',
}
ARTC_URL = 'https://www.oliveyoung.co.kr/store/goods/getGoodsArtcAjax.do'


class ArtcFetchFailed(RuntimeError):
    """고시 정보를 못 받았다. '전성분이 없다' 와 반드시 구분해야 한다."""


def fetch_artc(goods_no: str) -> str:
    """상품정보 고시 HTML. 못 받으면 ArtcFetchFailed 를 던진다.

    예전에는 비200 이면 None 을 돌려줬고, 호출부가 그걸 '전성분 없음
    (패치류/비화장품)' 으로 찍은 뒤 ingredients_fetched_at 까지 박았다.
    평소 조회는 ingredients_fetched_at IS NULL 로 대상을 고르므로, 403 한 번
    맞은 상품은 그대로 영구 누락이었다.
    2026-12-01 실측: 고정 지문 단발 요청으로 4개 중 3개가 403, 같은 상품을
    리뷰 수집 경로(지문 교체 + 재시도)로 치면 4개 전부 200 이었다.
    """
    r = cf_request_with_retries('GET', ARTC_URL, max_retries=4,
                                params={'goodsNo': goods_no},
                                headers=HEADERS, timeout=20)
    if r is None:
        raise ArtcFetchFailed('무응답')
    if r.status_code != 200:
        raise ArtcFetchFailed(f'HTTP {r.status_code}')
    return r.text


def has_article(html: str) -> bool:
    """고시 표에 항목이 하나라도 있는가.

    갓 올라온 상품은 200 을 주면서 <dl class="detail_info_list"> 가 통째로
    비어 있다(약 235바이트). 이건 '이 제품엔 전성분이 없다' 가 아니라
    '아직 안 올라왔다' 이므로, 찍어 두고 다시 안 보면 안 된다.
    """
    return bool(re.search(r'<dt[^>]*>', html))


def parse_ingredients(html: str) -> str | None:
    m = re.search(
        r'<dt[^>]*>화장품법에 따라 기재해야 하는 모든 성분</dt>\s*(?:<[^>]+>\s*)*<dd[^>]*>([\s\S]*?)</dd>',
        html, re.I
    )
    if not m:
        return None
    raw = re.sub(r'<[^>]+>', '', m.group(1))
    raw = raw.replace('&amp;', '&').replace('&nbsp;', ' ')
    raw = re.sub(r'\s+', ' ', raw).strip()
    return raw if len(raw) > 5 else None


def run(force: bool = False, ours_only: bool = False, limit: int = 0):
    conn = get_conn()
    conn.autocommit = True
    try:
        init_db(conn=conn)

        # 자사(is_competitor=false)를 먼저 처리 — 비교의 기준값이다.
        #
        # ours_only / limit 이 없으면 미수집 전부를 한 번에 돈다. 상품당
        # 1.5~3초라 경쟁사까지 끼면 수백 개 = 수십 분이고, 끝을 예측할 수 없어
        # 작업 스케줄러에 걸 수가 없었다. 실제로 이 수집기는 스케줄이 없고
        # 손으로만 돌았다 — 파수꾼의 '자사 전성분 장기 미수집' 은 울리는데 그걸
        # 해소할 자동화가 없는 상태였다. 범위를 끊을 수 있게 둘을 더한다.
        where = [] if force else ['ingredients_fetched_at IS NULL']
        if ours_only:
            where.append('NOT is_competitor')
        sql = 'SELECT goods_no, goods_name FROM products'
        if where:
            sql += ' WHERE ' + ' AND '.join(where)
        sql += ' ORDER BY is_competitor, goods_name'
        if limit > 0:
            sql += f' LIMIT {int(limit)}'

        with conn.cursor() as cur:
            cur.execute(sql)
            products = list(cur.fetchall())

        if not products:
            print("수집할 상품 없음 (이미 모두 완료)")
            return

        print(f"수집 대상: {len(products)}개\n")
        # 네 갈래를 따로 센다. 예전엔 뒤의 셋이 전부 '미기재' 한 줄이었다.
        ok = skipped = pending = failed = 0

        def stamp(raw):
            """결론이 난 것만 찍는다. 찍으면 다음 run 이 이 상품을 건너뛴다."""
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE products
                    SET ingredients_raw = %s, ingredients_fetched_at = %s
                    WHERE goods_no = %s
                """, (raw, date.today(), gno))

        for i, p in enumerate(products):
            gno = p['goods_no']
            name = (p['goods_name'] or '')[:40]
            print(f"  ({i+1}/{len(products)}) {name}")

            try:
                html = fetch_artc(gno)
            except ArtcFetchFailed as e:
                # 결론이 아니다. 찍지 않는다 — 다음 run 이 다시 본다.
                print(f"    ⚠ 수집 실패: {e} — 다음 run 에서 다시 본다")
                failed += 1
                time.sleep(random.uniform(1.5, 3.0))
                continue

            raw = parse_ingredients(html)
            if raw:
                stamp(raw)
                count = len([s for s in raw.split(',') if s.strip()])
                print(f"    ✅ {count}개 성분 | {raw[:60]}...")
                ok += 1
            elif not has_article(html):
                # 고시가 통째로 비었다 = 아직 안 올라왔다. 이것도 결론이 아니다.
                print(f"    … 상품정보 고시가 아직 비어 있다 — 다음 run 에서 다시 본다")
                pending += 1
            else:
                # 고시는 있는데 전성분 항목이 없다 = 진짜 미기재(패치류/비화장품).
                stamp(None)
                print(f"    ❌ 전성분 없음 (패치류/비화장품)")
                skipped += 1

            time.sleep(random.uniform(1.5, 3.0))

        print(f"\n=== 완료: 수집 {ok} / 미기재 {skipped} / 고시 미등록 {pending} / 수집실패 {failed} ===")
        if failed:
            print(f"[실패] {failed}개를 못 받았다 — 차단일 수 있다. 다음 run 이 다시 본다.")
            return 1
        return 0
    finally:
        conn.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--force', action='store_true', help='이미 수집된 상품도 재수집')
    parser.add_argument('--ours-only', action='store_true', help='자사 상품만')
    parser.add_argument('--limit', type=int, default=0, help='이번 실행에서 처리할 최대 개수 (0=제한 없음)')
    args = parser.parse_args()
    sys.exit(run(force=args.force, ours_only=args.ours_only, limit=args.limit) or 0)
