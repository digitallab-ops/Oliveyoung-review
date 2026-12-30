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
import random
import urllib.request
from datetime import date

try:
    from curl_cffi import requests as cf_requests
    _USE_CFFI = True
except ImportError:
    import requests as cf_requests
    _USE_CFFI = False

# 흉내낼 브라우저 지문. 하나로 고정하면 그게 막히는 날 통째로 멈춘다.
# pipeline.py 가 2026-10-22 에 실측해 둔 목록과 같다:
#   chrome120 403 · chrome124 403 · chrome131 403
#   chrome133a 200 · chrome136 200 · safari18_0 200 · firefox135 200
# 리뷰(pipeline)는 그때, 랭킹(rank_collector)은 2026-12-29 에 고쳤는데
# 프로모만 chrome124 에 남아 있었다 — 실측에서 이미 403 으로 나온 지문이다.
# 2026-12-30 08:00·09:10 두 번 다 워밍업·올영픽이 전부 403 이라 0건이었다.
# 그날 재실측: chrome124 403 / chrome136 200 (워밍업·올영픽 모두).
_IMPERSONATE_CHAIN = ["chrome136", "chrome133a", "firefox135", "safari18_0"]
_imp_idx = 0


def _impersonate():
    """지금 쓸 지문. curl_cffi 가 없으면 None — 평범한 requests 로 간다."""
    if not _USE_CFFI:
        return None
    return _IMPERSONATE_CHAIN[_imp_idx % len(_IMPERSONATE_CHAIN)]


def rotate_impersonate():
    """막혔을 때 다음 지문으로 바꾼다."""
    global _imp_idx
    _imp_idx += 1
    return _impersonate()


class FetchError(Exception):
    """요청이 실패했다.

    '목록의 끝' 과 반드시 구별해야 한다. 빈 리스트로 돌려주면 페이지네이션이
    그걸 끝으로 읽고, 2페이지가 500 인 날 1페이지 10개가 그날 전부인 것처럼
    저장된다 — 26개짜리 정상 스냅샷이 10개로 덮인다.
    """


class Blocked(FetchError):
    """사이트가 막았다(403). 같은 지문으로 다시 때려야 소용없다."""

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

# curl_cffi 는 impersonate 지문에 맞는 User-Agent·sec-ch-ua 를 알아서 붙인다.
# 위 BASE_HEADERS 를 그대로 넘기면 그걸 덮어써서, TLS 지문은 chrome124 인데
# 헤더는 "나 Chrome/148 이야" 라고 말하는 꼴이 된다. 평범한 요청보다 더 수상하다.
# 지문을 쓸 때는 지문과 무관한 것만 넘기고 나머지는 curl_cffi 에 맡긴다.
# BASE_HEADERS 는 curl_cffi 가 없는 환경용으로 남겨 둔다 — 그땐 우리가
# User-Agent 를 안 주면 python-requests 라고 광고하게 된다.
_SITE_HEADERS = {
    'Accept-Language': 'ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7',
}


def _headers(extra: dict | None = None) -> dict:
    h = dict(_SITE_HEADERS) if _USE_CFFI else dict(BASE_HEADERS)
    if extra:
        h.update(extra)
    return h

# 올영픽 — 매월 기획전 교체. dispCatNo를 이벤트 목록에서 자동 탐색
OLIVEPICK_URL = 'https://www.oliveyoung.co.kr/store/planshop/getPlanShopDetail.do'
# fallback — 자동 탐색(fetch_olivepick_catno)이 실패했을 때만 쓴다.
# 올영픽은 기획전이 바뀔 때마다 dispCatNo 가 바뀌므로 이 값은 반드시 낡는다.
# 바뀌면 수집기가 슬랙으로 알려 주니 그때 갱신한다.
# 2026-12-30 확인: 낡은 500000100019B98 은 200 을 주면서 상품이 0개인 빈 페이지다.
# 자동 탐색이 막히면(그날 403 으로 막혔다) 폴백마저 0건이라 수집이 통째로 빈다.
OLIVEPICK_CAT = '500000100019BUL'  # 2026-12 기획전 (이전: 500000100019B98, 2026-11)
# 이 폴백이 유효한 달. 달이 바뀌면 같은 dispCatNo 는 '지난달 기획전' 이다 —
# 살아 있으면 200 에 상품도 꽉 차서, 지난달 올영픽을 오늘 것으로 저장하고도
# 수집량 점검을 통과한다(0건이 아니니까). 2026-08~09 올영픽 두 달 공백이
# 이 모양이었다. 달이 다르면 폴백을 아예 쓰지 않고 실패로 끝낸다.
OLIVEPICK_CAT_MONTH = '2026-12'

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
# '목록의 끝' 응답의 본문 크기 상한. 2026-12-30 실측:
#   p1~p3 정상 11,000~20,000바이트 · p4(끝) 39바이트 · 차단 본문 약 48,000바이트
# 끝은 39바이트뿐이라 여유를 둬도 정상·차단 어느 쪽과도 안 겹친다.
HOTDEAL_EMPTY_MAX_BYTES = 500


def make_session():
    """지금 지문으로 새 세션을 연다.

    curl_cffi 의 impersonate 는 세션을 만들 때 고정된다. 지문을 바꿨으면
    세션도 새로 열어야 한다 — 기존 세션에 다음 지문을 끼울 방법은 없다.
    """
    if _USE_CFFI:
        return cf_requests.Session(impersonate=_impersonate())
    return cf_requests.Session()


def warm_session(session) -> bool:
    """오특 메인을 한 번 방문해 세션 쿠키를 받는다.

    False 는 '막혔다'는 뜻이다. 이 함수가 막히면 오특은 건너뛰지만 올영픽은
    계속 간다 — 12/23·12/26·12/27 처럼 워밍업만 막히고 올영픽은 169개를
    정상 수집한 날이 실제로 있었다.
    """
    imp = _impersonate() or '없음'
    try:
        r = session.get(HOTDEAL_MAIN_URL, headers=_headers(), timeout=20)
        if r.status_code != 200:
            print(f'  세션 워밍업 차단 — 오특 메인 HTTP {r.status_code} (지문 {imp})')
            return False
        n_cookies = len(dict(getattr(session, 'cookies', None) or {}))
        print(f'  세션 워밍업 완료 (쿠키 {n_cookies}개, 지문 {imp})')
        return True
    except Exception as e:
        print(f'  세션 워밍업 실패 (지문 {imp}): {e}')
        return False


def warm_session_retry():
    """막히면 지문을 바꿔 가며 다시 깨운다. (세션, 성공여부) 를 돌려준다."""
    tries = len(_IMPERSONATE_CHAIN) if _USE_CFFI else 1
    session = make_session()
    for i in range(tries):
        if warm_session(session):
            return session, True
        if i < tries - 1:
            nxt = rotate_impersonate()
            print(f'    → 지문을 {nxt} 로 바꿔 다시 깨운다 ({i + 2}/{tries})')
            time.sleep(random.uniform(5, 12))
            session = make_session()
    print('  세션 워밍업 전부 실패 — 지문 체인이 통째로 막혔다')
    return session, False


def rewarm_after_block():
    """막힌 지문을 버리고 다음 지문으로 세션을 다시 깬다."""
    nxt = rotate_impersonate() or '없음'
    print(f'    → 지문을 {nxt} 로 바꿔 세션을 다시 깬다')
    time.sleep(random.uniform(5, 12))
    return warm_session_retry()


def recover_session(session, warmup_ok: bool, blocked_parts: list[str]):
    """403 을 맞은 뒤 지문을 바꿔 세션을 되살린다.

    (세션, warmup_ok, 살아났는지) 를 돌려준다.

    다시 깨우기가 실패하면 원래 세션을 그대로 쥔다 — 실패한 세션으로 갈아타면
    워밍업이 됐던 날에도 막힌 세션을 들고 오특까지 가게 된다.
    """
    new_session, ok = rewarm_after_block()
    if not ok:
        return session, warmup_ok, False
    if not warmup_ok:
        # 다시 깬 세션은 오특 워밍업과 같은 것이다. 여기서 살아났으면 오특도
        # 받을 수 있다 — 앞서 적어 둔 '세션 워밍업' 차단을 거둬야 건너뛰지 않는다.
        print('    → 세션이 살아났다. 오특도 다시 받는다')
        warmup_ok = True
        if '세션 워밍업' in blocked_parts:
            blocked_parts.remove('세션 워밍업')
    return new_session, warmup_ok, True


def fetch_event_list(session):
    """이벤트 목록 HTML 을 한 번 받아 soup 으로 돌려준다.

    올영픽 dispCatNo 와 셀퓨전씨 이벤트가 같은 페이지에서 나온다. 예전엔 각자
    한 번씩 받아, 막히는 날 같은 엔드포인트를 두 번 때리고 두 번 다 조용히
    빈손으로 끝났다.

    403 을 삼키면 안 된다. 삼키면 호출하는 쪽이 '이벤트 목록 구조가 바뀌었다'
    와 '막혔다' 를 구별하지 못한다 — 2026-12-30 08:00·09:10 이 그랬다.
    자동 탐색이 403 으로 막혔는데 로그에는 '자동 탐색 실패' 만 남아, 파수꾼은
    dispCatNo 형식이 바뀐 걸로 읽었다. 실제로는 지문(chrome124)이 막힌 것이고
    그날 10:51 에 chrome136 으로는 같은 dispCatNo 가 그대로 200 이었다.
    """
    r = session.get(EVENT_LIST_URL, headers=_headers(), timeout=20)
    imp = _impersonate() or '없음'
    if r.status_code == 403:
        # 같은 지문으로 다시 때려야 소용없다. 호출한 쪽이 지문을 바꿔 세션을
        # 다시 깨고 한 번 더 시도한다.
        raise Blocked(f'이벤트 목록 HTTP 403 (지문 {imp})')
    if r.status_code != 200:
        raise FetchError(f'이벤트 목록 HTTP {r.status_code} (지문 {imp})')
    return BeautifulSoup(r.text, 'html.parser')


def parse_olivepick_catno(soup) -> str | None:
    """이벤트 목록에서 올영픽 dispCatNo 를 찾는다. 못 찾으면 None."""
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
    return None


def parse_brand_events(soup) -> list[dict]:
    """이벤트 목록에서 셀퓨전씨 관련 이벤트를 추린다."""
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


def fetch_olivepick_catno(session, soup=None) -> str | None:
    """이벤트 목록에서 올영픽 dispCatNo 동적 탐색.

    None 은 '이벤트 목록에 올영픽이 없더라' 는 뜻이어야 한다. 막힌 것까지
    None 으로 돌려주면 호출하는 쪽이 폴백으로 조용히 내려간다 — 폴백이
    만료된 달이면 올영픽을 통째로 건너뛰고, 그게 다음 지문이면 받을 수
    있었던 날에도 똑같이 일어난다. 막혔으면 Blocked 를 올린다.
    """
    return parse_olivepick_catno(fetch_event_list(session) if soup is None else soup)


def fetch_brand_events(session, soup=None) -> list[dict]:
    """이벤트 목록에서 셀퓨전씨 관련 이벤트 탐색.

    빈 리스트는 '이벤트가 없다' 는 뜻이어야 한다. 막힌 걸 [] 로 돌려주면
    '셀퓨전씨 이벤트 없음' 과 로그가 똑같아서, 진짜 이벤트가 열린 날을
    통째로 놓치고도 아무도 모른다.
    """
    return parse_brand_events(fetch_event_list(session) if soup is None else soup)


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
        headers=_headers(),
        timeout=20,
    )
    if r.status_code == 403:
        # 403 은 '이 지문이 막혔다'는 뜻이다. 같은 조건으로 다시 때려야 소용없다.
        # 호출한 쪽이 지문을 바꿔 세션을 다시 깨고 한 번 더 시도한다.
        raise Blocked(f'올영픽 HTTP 403 (지문 {_impersonate() or "없음"})')
    if r.status_code != 200:
        print(f'  올영픽 HTTP {r.status_code} (지문 {_impersonate() or "없음"})')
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
    headers = _headers({
        'Referer': HOTDEAL_MAIN_URL,
        'X-Requested-With': 'XMLHttpRequest',
        'Accept': '*/*',
    })
    r = session.get(HOTDEAL_AJAX_URL, params=params, headers=headers, timeout=15)
    if r.status_code == 403:
        raise Blocked(f'오특 HTTP 403 (p{page_idx}, 지문 {_impersonate() or "없음"})')
    if r.status_code != 200:
        # 빈 리스트로 돌려주면 안 된다. 호출하는 쪽이 '목록의 끝' 으로 읽는다.
        raise FetchError(f'오특 HTTP {r.status_code} (p{page_idx})')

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

    # 200 인데 상품이 0개다. 두 가지가 섞여 있어 반드시 구별해야 한다.
    #   목록의 끝 — 본문이 거의 비어 있다(2026-12-30 실측: 39바이트).
    #   차단 페이지 — 200 으로 내려오지만 본문이 크다(같은 날 403 본문 약 48KB).
    # 구별 없이 빈 리스트를 돌려주면 호출하는 쪽이 둘 다 '끝' 으로 읽는다.
    # 2페이지가 차단 페이지인 날, 1페이지 10개가 '오늘 전부' 로 확정돼
    # 26개짜리 정상 스냅샷을 덮고 종료 코드까지 0 이 된다.
    if not results and len(r.text.strip()) > HOTDEAL_EMPTY_MAX_BYTES:
        raise FetchError(
            f'오특 p{page_idx}: 200 인데 {len(r.text)}바이트에서 상품 0개 '
            f'— 차단 페이지 의심 (지문 {_impersonate() or "없음"})')
    return results


def fetch_all_hotdeal(session, today_str: str, flt_condition: str) -> tuple[list[dict], bool]:
    """(받은 것, 끝까지 받았는지) 를 돌려준다.

    두 번째가 False 면 '이게 오늘 전부' 라고 말할 수 없다는 뜻이다. 저장하지
    않고 비0 으로 끝낸다 — 2페이지가 403/500 인 날, 1페이지 10개로 26개짜리
    정상 스냅샷을 덮게 된다. 섞어 넣는 것도 안 된다(같은 순위가 둘씩 생긴다).
    """
    all_items = []
    for page in range(1, MAX_PAGES + 1):
        try:
            items = fetch_hotdeal_page(session, today_str, flt_condition, page)
        except FetchError as e:
            # 중간에 끊겼으면 거기까지 받은 건 버리지 않는다. 다만 '완전하지
            # 않다' 고 분명히 말한다. 한 건도 못 받았을 때만 위로 올려보낸다 —
            # 그래야 (403 이면) 지문을 바꿔 다시 시도한다.
            if all_items:
                print(f'    {e} — 여기까지 {len(all_items)}개. 끝까지 못 받았다')
                return all_items, False
            raise
        if not items:
            return all_items, True          # 목록의 끝
        all_items.extend(items)
        print(f'    p{page}: {len(items)}개')
        time.sleep(1)

    # MAX_PAGES 까지 꽉 찼다 — 뒤에 더 있을 수 있다. 정상은 20~30개(3페이지)라
    # 여기까지 왔으면 이상한 날이다. 완전하다고 단정하지 않는다.
    print(f'    경고: {MAX_PAGES}페이지를 다 채웠다 — 뒤가 더 있을 수 있다')
    return all_items, False


def save_items(conn, ptype: str, items: list[dict], our_goods: set, today: date):
    """그날 스냅샷을 통째로 갈아 끼운다.

    끝까지 받은 것만 여기 온다. 일부만 받은 걸 섞어 넣지 않는다 — 기존 26개에
    새 10개를 덮어쓰면 1~10위는 새 값, 11~26위는 옛 값이 남아 같은 순위가 둘씩
    생긴다. 받다 만 건 아예 저장하지 않고 비0 으로 끝내는 쪽이 낫다.

    autocommit 이면 DELETE 가 즉시 확정된다. 뒤이은 INSERT 가 중간에 터지면
    그날 스냅샷이 사라진 채로 남고, 다시 받을 때까지 그 날짜는 빈 날이 된다.
    한 트랜잭션으로 묶어 '전부 되거나 전부 안 되거나' 로 만든다.
    (detail_page_analyzer.py 의 _save_sections 와 같은 방식이다.)
    """
    prev_autocommit = conn.autocommit
    conn.autocommit = False
    try:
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
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.autocommit = prev_autocommit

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

    # 세션 워밍업 (오특용 Cloudflare 쿠키 취득). 막히면 지문을 바꿔 다시 깬다.
    print('세션 초기화...')
    session, warmup_ok = warm_session_retry()
    if warmup_ok:
        time.sleep(2)
    else:
        print('세션 워밍업 실패 — 오특 수집 건너뜀')
        send_alert(
            f'[OY] 프로모 세션 차단 ({today})\n'
            f'지문 {len(_IMPERSONATE_CHAIN)}개를 다 돌려도 막혔습니다.\n'
            f'오늘의 특가 수집 불가 — 올영픽은 계속 진행합니다.'
        )

    # 어디가 어떻게 어긋났는지 run() 끝에서 종료 코드로 바꾼다.
    blocked_parts: list[str] = []
    empty_parts: list[str] = []
    if not warmup_ok:
        blocked_parts.append('세션 워밍업')

    conn = get_conn()
    conn.autocommit = True

    try:
        init_db(conn=conn)

        with conn.cursor() as cur:
            cur.execute('SELECT goods_no FROM products WHERE is_competitor = FALSE')
            our_goods = {r['goods_no'] for r in cur.fetchall()}

        print(f'자사 상품 {len(our_goods)}개 기준\n')

        # ── 이벤트 목록 (올영픽 dispCatNo + 셀퓨전씨 이벤트가 같은 페이지) ──
        # 막히면 지문을 바꿔 한 번 더. 예전엔 여기서 403 을 삼키고 폴백으로
        # 내려갔다 — 워밍업·올영픽에는 지문 체인을 달아 놓고 이 자리만 빠져
        # 있었다. 폴백이 만료된 달이면 올영픽을 통째로 건너뛰고, 셀퓨전씨
        # 이벤트는 '없음' 으로 찍힌다. 둘 다 다음 지문이면 받을 수 있었다.
        print('[이벤트 목록] 조회...')
        evt_soup = None
        for attempt in range(2):
            try:
                evt_soup = fetch_event_list(session)
                break
            except Blocked as e:
                print(f'  {e}')
                if attempt == 0:
                    session, warmup_ok, ok = recover_session(
                        session, warmup_ok, blocked_parts)
                    if ok:
                        continue
                blocked_parts.append('이벤트 목록')
                send_alert(
                    f'[이벤트 목록 차단] {today}\n'
                    f'{e}\n'
                    f'지문 {len(_IMPERSONATE_CHAIN)}개를 다 돌려도 403 입니다.\n'
                    f'올영픽 dispCatNo 자동 탐색과 셀퓨전씨 이벤트 탐색을 못 했습니다.'
                )
                break
            except FetchError as e:
                print(f'  {e}')
                empty_parts.append('이벤트 목록')
                send_alert(f'[이벤트 목록 조회 실패] {today}\n{e}')
                break
            except Exception as e:
                print(f'  오류: {e}')
                empty_parts.append('이벤트 목록(예외)')
                send_alert(f'[이벤트 목록 조회 오류] {today} 예외 발생\n{e}')
                break
        time.sleep(1)

        # ── 올영픽 — 자동 탐색 후 fallback ──
        print('[올영픽] dispCatNo 자동 탐색...')
        detected_catno = parse_olivepick_catno(evt_soup) if evt_soup is not None else None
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
        active_catno = detected_catno
        if not detected_catno:
            # 조용히 넘어가면 안 된다. 폴백 dispCatNo 는 지난 기획전 것이라
            # 반드시 낡는다. 그게 아직 살아 있으면 '지난달 올영픽' 을 오늘 것으로
            # 수집하고도 수집량 점검은 통과한다 — 0건이 아니기 때문이다.
            # 2026-08~09 올영픽 두 달 공백이 이 모양이었다.
            this_month = today.strftime('%Y-%m')
            if this_month == OLIVEPICK_CAT_MONTH:
                # 같은 달이면 폴백은 '이번 달 기획전' 이 맞다. 써도 된다.
                active_catno = OLIVEPICK_CAT
                print(f'  자동 탐색 실패 — fallback: {OLIVEPICK_CAT} '
                      f'(같은 달 {OLIVEPICK_CAT_MONTH})')
                send_alert(
                    f'[올영픽] dispCatNo 자동 탐색 실패 ({today})\n'
                    f'같은 달 폴백 값으로 수집했습니다: {OLIVEPICK_CAT}\n'
                    f'이벤트 목록이 왜 안 열렸는지 확인하세요.'
                )
            else:
                # 달이 다르다. 폴백은 지난달 기획전이고, 그걸 오늘 것으로 넣으면
                # 틀린 데이터가 조용히 쌓인다. 안 받는 쪽이 낫다 — 비0 으로
                # 끝나니 스케줄러와 슬랙이 바로 알려 준다.
                print(f'  ❌ 자동 탐색 실패 — 폴백 {OLIVEPICK_CAT} 은 '
                      f'{OLIVEPICK_CAT_MONTH} 것이라 {this_month} 에 쓸 수 없다')
                empty_parts.append('올영픽(폴백 만료)')
                send_alert(
                    f'[올영픽] dispCatNo 자동 탐색 실패 ({today})\n'
                    f'폴백 {OLIVEPICK_CAT} 은 {OLIVEPICK_CAT_MONTH} 기획전이라\n'
                    f'{this_month} 데이터로 저장하지 않고 건너뛰었습니다.\n'
                    f'promo_collector.py 의 OLIVEPICK_CAT / OLIVEPICK_CAT_MONTH 를\n'
                    f'이번 달 값으로 갱신하세요.'
                )
        time.sleep(1)

        # ── 브랜드 이벤트 탐색 ── (위에서 받아 둔 이벤트 목록을 그대로 쓴다)
        print('[브랜드 이벤트] 셀퓨전씨 이벤트 탐색...')
        if evt_soup is None:
            # '없음' 이라고 찍으면 안 된다. 못 본 것과 없는 것은 다르다 —
            # 셀퓨전씨 이벤트가 열린 날이 막힌 날과 겹치면 통째로 놓친다.
            print('  이벤트 목록을 못 받아 탐색하지 못했다 (없다는 뜻이 아니다)')
        else:
            brand_evts = parse_brand_events(evt_soup)
            if brand_evts:
                for evt in brand_evts:
                    print(f'  발견: {evt["evt_nm"]} | {evt["title"]} | {evt["period"]}')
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

        items = []
        olivepick_done = False
        # active_catno 가 없다는 건 '믿을 수 있는 dispCatNo 가 없다' 는 뜻이다.
        # 지난달 기획전을 오늘 것으로 넣느니 안 받는다(위 폴백 만료 분기).
        attempts = 2 if active_catno else 0
        print('[올영픽] 수집 중...' if active_catno
              else '[올영픽] 쓸 수 있는 dispCatNo 가 없어 건너뜀')
        for attempt in range(attempts):
            try:
                items = fetch_olivepick(session, active_catno)
                olivepick_done = True
                break
            except Blocked as e:
                print(f'  {e}')
                if attempt == 0:
                    session, warmup_ok, ok = recover_session(
                        session, warmup_ok, blocked_parts)
                    if ok:
                        continue
                blocked_parts.append('올영픽')
                send_alert(
                    f'[올영픽 차단] {today}\n'
                    f'{e}\n'
                    f'지문 {len(_IMPERSONATE_CHAIN)}개를 다 돌려도 403 입니다.'
                )
                break
            except Exception as e:
                print(f'  오류: {e}')
                send_alert(f'[올영픽 수집 오류] {today} 예외 발생\n{e}')
                empty_parts.append('올영픽(예외)')
                break

        if olivepick_done:
            print(f'  총 {len(items)}개 상품')
            if items:
                save_items(conn, 'olivepick', items, our_goods, today)
            else:
                print('  ❌ 올영픽 0건 — dispCatNo 확인 필요')
                empty_parts.append('올영픽')
                send_alert(
                    f'[올영픽 수집 오류] {today} 상품 0건\n'
                    f'이벤트 페이지 URL이 변경되었을 수 있습니다.\n'
                    f'promo_collector.py의 OLIVEPICK_CAT 값을 확인해주세요.'
                )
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
                items, complete = fetch_all_hotdeal(session, today_str, flt_cond)
                print(f'  총 {len(items)}개 상품' + ('' if complete else ' (일부)'))
                if items and not complete:
                    # 받다 말았다. 저장하지 않는다 — 기존 스냅샷을 일부로 덮지도,
                    # 거기에 섞어 넣어 같은 순위를 둘씩 만들지도 않는다.
                    print(f'  ❌ {label} 일부만 받아 저장하지 않았다 ({len(items)}개)')
                    empty_parts.append(f'{label}(일부)')
                    send_alert(
                        f'[{label} 일부만 수집] {today}\n'
                        f'{len(items)}개까지만 받아 저장하지 않았습니다(정상 20~30개).\n'
                        f'기존 스냅샷은 그대로입니다.'
                    )
                elif items:
                    save_items(conn, ptype, items, our_goods, today)
                else:
                    print(f'  ❌ {label} 0건')
                    empty_parts.append(label)
                    send_alert(f'[{label} 수집 오류] {today} 상품 0건\n수동으로 확인이 필요합니다.')
            except Blocked as e:
                print(f'  {e}')
                blocked_parts.append(label)
                send_alert(f'[{label} 차단] {today}\n{e}')
            except FetchError as e:
                print(f'  {e}')
                empty_parts.append(f'{label}(요청 실패)')
                send_alert(f'[{label} 수집 오류] {today}\n{e}')
            except Exception as e:
                print(f'  오류: {e}')
                empty_parts.append(f'{label}(예외)')
                send_alert(f'[{label} 수집 오류] {today} 예외 발생\n{e}')
            time.sleep(2)

        # 워밍업이 막혀 건너뛴 오특도 '안 받은 것' 이다. 위 루프는 수집 자체를
        # 하지 않으니 여기서 따로 센다.
        if not warmup_ok:
            for _, label, _ in HOTDEAL_CONDITIONS:
                blocked_parts.append(label)

        print('\n=== 완료 ===')
        revalidate_vercel()

        # 0건·차단을 0(성공)으로 끝내면 작업 스케줄러에는 0x0 으로 남아 아무도
        # 안 본다. 2026-12-30 08:00·09:10 이 그랬다 — 워밍업도 올영픽도 전부
        # 403 이라 두 번 다 0건인데 결과는 '성공' 이었고, 파수꾼 ❌ 2건은
        # 성공 알림 뒤에 묻혔다. 비0 으로 끝내야 _common.ps1 이 실패로 잡고
        # 슬랙에 '왜' 가 담긴 줄을 보낸다.
        # ❌ 로 시작해야 _common.ps1 이 이 줄을 슬랙에 그대로 싣는다. 안 그러면
        # 'FAILED (exit=7)' 만 가고 '왜' 를 보려면 로그를 열어야 한다.
        if blocked_parts:
            print(f'\n❌ [실패] 올리브영이 막았다 — {", ".join(blocked_parts)} '
                  f'(지문 체인 {_IMPERSONATE_CHAIN})')
            return 7
        if empty_parts:
            print(f'\n❌ [실패] 수집 0건 — {", ".join(empty_parts)}')
            return 8
        return 0

    finally:
        conn.close()


if __name__ == '__main__':
    sys.exit(run() or 0)
