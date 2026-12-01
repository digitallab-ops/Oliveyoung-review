"""
올리브영 프로모션 수집기 — 올영픽 + 오늘의 특가(하루특가)
실행: python collector/promo_collector.py

올영픽: getPlanShopDetail.do?dispCatNo=500000100018752
  - 월 단위 큐레이션, 같은 dispCatNo에 상품만 교체되는 구조
  - HTML 직접 파싱 (AJAX 불필요)

오특: getHotdealPagingListAjax.do
  - 일 단위, 세션 쿠키 필요 (메인 페이지 방문 후 요청)
  - pageIdx=1,2,... 페이지네이션
"""
import os
import sys
import re
import time
import json
import urllib.request
from datetime import date

try:
    from curl_cffi import requests as cf_requests
    _USE_CFFI = True
except ImportError:
    import requests as cf_requests
    _USE_CFFI = False

from bs4 import BeautifulSoup
from dotenv import load_dotenv

load_dotenv()

# SWIT 로 알림을 보내던 시절의 이름이 남아 있었다. .env 에는 SLACK_WEBHOOK_URL 만
# 있어서 send_alert 가 전부 "[알림 미설정]" 만 찍고 사라졌다 — 올영픽 월 교체 감지,
# dispCatNo 변경 같은 중요한 알림 59건이 아무 데도 가지 않았다.
# 예전 이름도 계속 받아 준다(환경에 따라 아직 쓰고 있을 수 있다).
SWIT_WEBHOOK = os.getenv('SLACK_WEBHOOK_URL', '') or os.getenv('SWIT_WEBHOOK_URL', '')


def revalidate_vercel():
    app_url = os.getenv('APP_URL', '').rstrip('/')
    if not app_url:
        return
    # 시크릿 없이 부르면 라우트가 401 로 거절한다. pipeline.py 만 보내고 있어서
    # 나머지 수집기의 캐시 무효화가 전부 실패하고 있었다(오늘 하루 401 16건).
    # 매시간 도는 rank_collector 가 여기 포함돼 AI 요약 캐시도 안 채워졌다.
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
        # 10초로 두면 실제로는 성공했는데 매번 timeout 으로 찍혀
        # 진짜 장애와 구분이 안 된다. 서버 상한에 맞춰 70초로 둔다.
        urllib.request.urlopen(req, timeout=70)
        print('  Vercel 캐시 초기화 완료')
    except Exception as e:
        print(f'  Vercel 캐시 초기화 실패: {e}')


def send_alert(text: str):
    if not SWIT_WEBHOOK:
        print(f'  [알림 미설정] {text}')
        return
    try:
        payload = json.dumps({'text': text}).encode('utf-8')
        req = urllib.request.Request(
            SWIT_WEBHOOK,
            data=payload,
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        urllib.request.urlopen(req, timeout=10)
        print('  슬랙 알림 전송 완료')
    except Exception as e:
        print(f'  슬랙 알림 전송 실패: {e}')
sys.path.append(os.path.dirname(os.path.dirname(__file__)))

from db.schema import get_conn, init_db
from collector.naming import dedupe_brand

BASE_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36',
    'Accept-Language': 'ko-KR,ko;q=0.9',
    'Accept': 'text/html,application/xhtml+xml,*/*;q=0.9',
}

# 올영픽 — 매월 기획전 교체. dispCatNo를 이벤트 목록에서 자동 탐색
OLIVEPICK_URL = 'https://www.oliveyoung.co.kr/store/planshop/getPlanShopDetail.do'
# fallback — 자동 탐색(fetch_olivepick_catno)이 실패했을 때만 쓴다.
# 올영픽은 기획전이 바뀔 때마다 dispCatNo 가 바뀌므로 이 값은 반드시 낡는다.
# 바뀌면 수집기가 슬랙으로 알려 주니 그때 갱신한다.
OLIVEPICK_CAT = '500000100019B98'  # 2026-11 기획전 (이전: 5000001000199QH, 2026-09)

EVENT_LIST_URL = 'https://www.oliveyoung.co.kr/store/main/getEventList.do'
OLIVEPICK_EVT_KEYWORDS = ['올영PICK', '올영픽', 'OLIVEYOUNG PICK']
BRAND_EVT_KEYWORDS = ['셀퓨전씨', 'cellfusionc', 'cell fusion c']

# 오특
HOTDEAL_MAIN_URL = 'https://www.oliveyoung.co.kr/store/main/getHotdealList.do'
HOTDEAL_AJAX_URL = 'https://www.oliveyoung.co.kr/store/main/getHotdealPagingListAjax.do'
HOTDEAL_CONDITIONS = [
    ('today_deal', '오늘의 특가', '02'),
]
MAX_PAGES = 15


def make_session():
    if _USE_CFFI:
        return cf_requests.Session(impersonate='chrome124')
    return cf_requests.Session()


def fetch_olivepick_catno(session) -> str | None:
    """이벤트 목록에서 올영픽 dispCatNo 동적 탐색"""
    try:
        r = session.get(EVENT_LIST_URL, headers=BASE_HEADERS, timeout=20)
        if r.status_code != 200:
            return None
        soup = BeautifulSoup(r.text, 'html.parser')
        for li in soup.find_all('li'):
            evtNm_el = li.find('input', {'name': 'evtNm'})
            if not evtNm_el:
                continue
            if any(k in evtNm_el.get('value', '') for k in OLIVEPICK_EVT_KEYWORDS):
                urlInfo_el = li.find('input', {'name': 'urlInfo'})
                if urlInfo_el:
                    m = re.search(r'dispCatNo=([A-Za-z0-9]+)', urlInfo_el.get('value', ''))
                    if m:
                        return m.group(1)
    except Exception as e:
        print(f'  올영픽 자동 탐색 실패: {e}')
    return None


def fetch_brand_events(session) -> list[dict]:
    """이벤트 목록에서 셀퓨전씨 관련 이벤트 탐색"""
    try:
        r = session.get(EVENT_LIST_URL, headers=BASE_HEADERS, timeout=20)
        if r.status_code != 200:
            return []
        soup = BeautifulSoup(r.text, 'html.parser')
        results = []
        for li in soup.find_all('li'):
            evtNm_el = li.find('input', {'name': 'evtNm'})
            title_el = li.find('input', {'name': 'originalTitle'})
            urlInfo_el = li.find('input', {'name': 'urlInfo'})
            evt_nm = evtNm_el.get('value', '') if evtNm_el else ''
            title = title_el.get('value', '') if title_el else ''
            url_info = urlInfo_el.get('value', '') if urlInfo_el else ''
            if not (evt_nm or title):
                continue
            combined = (evt_nm + ' ' + title).lower()
            if any(k.lower() in combined for k in BRAND_EVT_KEYWORDS):
                date_el = li.select_one('.evt_date, .date, [class*="date"]')
                date_txt = date_el.get_text(strip=True) if date_el else ''
                results.append({
                    'evt_nm': evt_nm,
                    'title': title,
                    'url': url_info,
                    'period': date_txt,
                })
        return results
    except Exception as e:
        print(f'  브랜드 이벤트 탐색 실패: {e}')
        return []


def parse_prd_info(html: str) -> list[dict]:
    """공통 .prd_info 셀렉터로 상품 목록 파싱"""
    soup = BeautifulSoup(html, 'html.parser')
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
        name_el = item.select_one('.tx_name, .prd_name')
        name = dedupe_brand(name_el.get_text(strip=True) if name_el else '')
        results.append({'goods_no': goods_no, 'name': name, 'category_name': None})
    return results


def fetch_olivepick(session, catno: str = OLIVEPICK_CAT) -> list[dict]:
    """올영픽 기획전 페이지 전체 파싱 (카테고리 섹션 포함)"""
    r = session.get(
        OLIVEPICK_URL,
        params={'dispCatNo': catno},
        headers=BASE_HEADERS,
        timeout=20,
    )
    if r.status_code != 200:
        print(f'  올영픽 HTTP {r.status_code}')
        return []

    soup = BeautifulSoup(r.text, 'html.parser')
    seen = set()
    results = []
    current_category = None

    for el in soup.find_all(['h2', 'h3', 'h4', 'li']):
        if el.name in ('h2', 'h3', 'h4'):
            text = el.get_text(strip=True)
            if text and len(text) < 40:
                current_category = text
            continue

        prd = el.select_one('.prd_info')
        if not prd:
            continue
        link = (el or prd).select_one('a[href*="goodsNo"]')
        if not link:
            continue
        m = re.search(r'goodsNo=([A-Z0-9]+)', link.get('href', ''))
        if not m or m.group(1) in seen:
            continue
        goods_no = m.group(1)
        seen.add(goods_no)
        name_el = prd.select_one('.tx_name, .prd_name')
        name = dedupe_brand(name_el.get_text(strip=True) if name_el else '')
        results.append({
            'goods_no': goods_no,
            'name': name,
            'category_name': current_category,
        })

    # fallback: 카테고리 파싱 실패 시 기존 방식으로 재시도
    if not results:
        results = [{'goods_no': p['goods_no'], 'name': p['name'], 'category_name': None}
                   for p in parse_prd_info(r.text)]
    return results


def fetch_hotdeal_page(session, today_str: str, flt_condition: str, page_idx: int) -> list[dict]:
    """오특 AJAX 단일 페이지"""
    params = {
        'date': today_str,
        'pageIdx': page_idx,
        'fltCondition': flt_condition,
        'fltDispCatNo': '',
        'prdSort': 'rank',
    }
    headers = {
        **BASE_HEADERS,
        'Referer': HOTDEAL_MAIN_URL,
        'X-Requested-With': 'XMLHttpRequest',
        'Accept': '*/*',
    }
    r = session.get(HOTDEAL_AJAX_URL, params=params, headers=headers, timeout=15)
    if r.status_code != 200:
        return []

    # 오특은 data-impression 속성으로 파싱 (더 안정적)
    soup = BeautifulSoup(r.text, 'html.parser')
    seen = set()
    results = []
    for li in soup.select('li[data-impression]'):
        imp = li.get('data-impression', '')
        goods_no = imp.split('^')[0].strip()
        if not goods_no or not re.match(r'^[A-Z0-9]+$', goods_no) or goods_no in seen:
            continue
        seen.add(goods_no)
        name_el = li.select_one('.tx_name, .prd_name, img.pic-thumb')
        if name_el and name_el.name == 'img':
            name = name_el.get('alt', '')
        elif name_el:
            name = dedupe_brand(name_el.get_text(strip=True))
        else:
            link = li.select_one('a[href*="goodsNo"]')
            name = link.get('data-ref-goodsnm', '') if link else ''
        results.append({'goods_no': goods_no, 'name': name, 'category_name': None})
    return results


def fetch_all_hotdeal(session, today_str: str, flt_condition: str) -> list[dict]:
    all_items = []
    for page in range(1, MAX_PAGES + 1):
        items = fetch_hotdeal_page(session, today_str, flt_condition, page)
        if not items:
            break
        all_items.extend(items)
        print(f'    p{page}: {len(items)}개')
        time.sleep(1)
    return all_items


def save_items(conn, ptype: str, items: list[dict], our_goods: set, today: date):
    with conn.cursor() as cur:
        cur.execute(
            'DELETE FROM promo_items WHERE promo_type = %s AND collected_at = %s',
            (ptype, today)
        )
        for rank, item in enumerate(items, 1):
            is_ours = item['goods_no'] in our_goods
            cur.execute("""
                INSERT INTO promo_items
                    (promo_type, collected_at, rank_position, goods_no, goods_name, is_ours, category_name)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (promo_type, collected_at, goods_no) DO UPDATE SET
                    rank_position = EXCLUDED.rank_position,
                    goods_name    = EXCLUDED.goods_name,
                    is_ours       = EXCLUDED.is_ours,
                    category_name = EXCLUDED.category_name
            """, (ptype, today, rank, item['goods_no'], item['name'], is_ours, item.get('category_name')))

    our_hits = [(i + 1, it) for i, it in enumerate(items) if it['goods_no'] in our_goods]
    if our_hits:
        print('  자사 입점: ' + ', '.join(f"{r}위 {it['name']}" for r, it in our_hits))
    else:
        print('  자사 미입점')


def _check_olivepick_monthly_refresh(conn, today: date, our_goods: set):
    """매월 1일: 이번달 올영픽 vs 지난달 올영픽 비교 후 Swit 알림"""
    from datetime import timedelta

    # 지난달 마지막 수집일 가져오기
    with conn.cursor() as cur:
        cur.execute("""
            SELECT collected_at, COUNT(*) as cnt
            FROM promo_items
            WHERE promo_type = 'olivepick'
              AND collected_at < %s
            GROUP BY collected_at
            ORDER BY collected_at DESC
            LIMIT 1
        """, (today,))
        prev_row = cur.fetchone()

        cur.execute("""
            SELECT goods_no, goods_name, is_ours
            FROM promo_items
            WHERE promo_type = 'olivepick' AND collected_at = %s
        """, (today,))
        this_month = {r['goods_no']: r for r in cur.fetchall()}

    if not this_month:
        send_alert(f'[올영픽 월 교체 확인 실패] {today} 수집 데이터 없음')
        return

    our_hits = [r for r in this_month.values() if r['is_ours']]

    if not prev_row:
        lines = [f'[올영픽 7월호 수집 완료] {today}',
                 f'총 {len(this_month)}개 상품']
        if our_hits:
            lines.append('✅ 자사 입점: ' + ', '.join(r['goods_name'] for r in our_hits))
        else:
            lines.append('❌ 자사 미입점')
        send_alert('\n'.join(lines))
        return

    prev_date = prev_row['collected_at']
    with conn.cursor() as cur:
        cur.execute("""
            SELECT goods_no, goods_name, is_ours
            FROM promo_items
            WHERE promo_type = 'olivepick' AND collected_at = %s
        """, (prev_date,))
        prev_month = {r['goods_no']: r for r in cur.fetchall()}

    new_items  = [r for gn, r in this_month.items() if gn not in prev_month]
    gone_items = [r for gn, r in prev_month.items() if gn not in this_month]
    unchanged  = len(this_month) - len(new_items)

    lines = [f'[올영픽 월 교체 감지] {prev_date} → {today}',
             f'총 {len(this_month)}개 (신규 {len(new_items)}개 / 제외 {len(gone_items)}개 / 유지 {unchanged}개)']

    if our_hits:
        lines.append('✅ 자사 입점: ' + ', '.join(r['goods_name'] for r in our_hits))
    else:
        lines.append('❌ 자사 미입점')

    if new_items:
        lines.append('신규 입점: ' + ', '.join(r['goods_name'] for r in new_items[:5])
                     + (f' 외 {len(new_items)-5}개' if len(new_items) > 5 else ''))

    print('\n'.join(lines))
    send_alert('\n'.join(lines))


def run():
    today = date.today()
    today_str = today.strftime('%Y%m%d')
    print(f'=== 올리브영 프로모션 수집 ({today}) ===\n')

    session = make_session()

    # 세션 워밍업 (오특용 Cloudflare 쿠키 취득)
    print('세션 초기화...')
    warmup_ok = False
    try:
        r = session.get(HOTDEAL_MAIN_URL, headers=BASE_HEADERS, timeout=20)
        if r.status_code == 200:
            warmup_ok = True
            print('세션 OK\n')
            time.sleep(2)
        else:
            print(f'세션 워밍업 실패 ({r.status_code}) — 오특 수집 건너뜀')
            send_alert(f'[OY] 프로모 세션 차단 ({r.status_code})\n오늘의 특가 수집 불가 — 올영픽은 계속 진행합니다.')
    except Exception as e:
        print(f'세션 워밍업 오류: {e} — 오특 수집 건너뜀')
        send_alert(f'[OY] 프로모 세션 오류\n{e}')

    conn = get_conn()
    conn.autocommit = True

    try:
        init_db(conn=conn)

        with conn.cursor() as cur:
            cur.execute('SELECT goods_no FROM products WHERE is_competitor = FALSE')
            our_goods = {r['goods_no'] for r in cur.fetchall()}

        print(f'자사 상품 {len(our_goods)}개 기준\n')

        # ── 올영픽 — 자동 탐색 후 fallback ──
        print('[올영픽] dispCatNo 자동 탐색...')
        detected_catno = fetch_olivepick_catno(session)
        if detected_catno:
            if detected_catno != OLIVEPICK_CAT:
                print(f'  새 dispCatNo 감지: {detected_catno} (기존: {OLIVEPICK_CAT})')
                send_alert(
                    f'[올영픽] 새 기획전 감지 ({today})\n'
                    f'dispCatNo: {detected_catno}\n'
                    f'promo_collector.py OLIVEPICK_CAT를 업데이트하세요.'
                )
            else:
                print(f'  dispCatNo 확인: {detected_catno}')
        else:
            # 조용히 넘어가면 안 된다. 폴백 dispCatNo 는 지난 기획전 것이라
            # 반드시 낡는다. 그게 아직 살아 있으면 '지난달 올영픽' 을 오늘 것으로
            # 수집하고도 수집량 점검은 통과한다 — 0건이 아니기 때문이다.
            # 2026-08~09 올영픽 두 달 공백이 이 모양이었다.
            print(f'  자동 탐색 실패 — fallback: {OLIVEPICK_CAT}')
            send_alert(
                f'[올영픽] dispCatNo 자동 탐색 실패 ({today})\n'
                f'지난 기획전 값으로 폴백했습니다: {OLIVEPICK_CAT}\n'
                f'오늘 수집된 올영픽이 이번 달 것이 맞는지 확인하세요.'
            )
        active_catno = detected_catno or OLIVEPICK_CAT
        time.sleep(1)

        # ── 브랜드 이벤트 탐색 ──
        print('[브랜드 이벤트] 셀퓨전씨 이벤트 탐색...')
        brand_evts = fetch_brand_events(session)
        if brand_evts:
            for evt in brand_evts:
                print(f'  발견: {evt["evt_nm"]} | {evt["title"]} | {evt["period"]}')
            names = ', '.join(e['evt_nm'] for e in brand_evts)
            send_alert(
                f'[셀퓨전씨 이벤트 발견] {today}\n'
                + '\n'.join(
                    f'· {e["evt_nm"]} — {e["title"]} ({e["period"]})\n  {e["url"]}'
                    for e in brand_evts
                )
            )
        else:
            print('  셀퓨전씨 이벤트 없음')
        time.sleep(1)

        print('[올영픽] 수집 중...')
        try:
            items = fetch_olivepick(session, active_catno)
            print(f'  총 {len(items)}개 상품')
            if items:
                save_items(conn, 'olivepick', items, our_goods, today)
            else:
                print('  경고: 상품 없음 — dispCatNo 확인 필요')
                send_alert(
                    f'[올영픽 수집 오류] {today} 상품 0건\n'
                    f'이벤트 페이지 URL이 변경되었을 수 있습니다.\n'
                    f'promo_collector.py의 OLIVEPICK_CAT 값을 확인해주세요.'
                )
        except Exception as e:
            print(f'  오류: {e}')
            send_alert(f'[올영픽 수집 오류] {today} 예외 발생\n{e}')
        time.sleep(2)

        # ── 올영픽 월 교체 체크 (매월 1일) ──
        if today.day == 1:
            _check_olivepick_monthly_refresh(conn, today, our_goods)

        # ── 오늘의 특가 ──
        for ptype, label, flt_cond in HOTDEAL_CONDITIONS:
            if not warmup_ok:
                print(f'[{label}] 세션 워밍업 실패로 건너뜀')
                continue
            print(f'[{label}] 수집 중...')
            try:
                items = fetch_all_hotdeal(session, today_str, flt_cond)
                print(f'  총 {len(items)}개 상품')
                if items:
                    save_items(conn, ptype, items, our_goods, today)
                else:
                    print('  경고: 상품 없음')
                    send_alert(f'[{label} 수집 오류] {today} 상품 0건\n수동으로 확인이 필요합니다.')
            except Exception as e:
                print(f'  오류: {e}')
                send_alert(f'[{label} 수집 오류] {today} 예외 발생\n{e}')
            time.sleep(2)

        print('\n=== 완료 ===')
        revalidate_vercel()

    finally:
        conn.close()


if __name__ == '__main__':
    run()
