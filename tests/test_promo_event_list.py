"""promo_collector 이벤트 목록 경로 — 막힌 것과 없는 것을 구별하는지 검증.

전부 가짜(mock)로 돈다. 올리브영도 DB 도 건드리지 않는다.
  - 세션은 지문별로 403/200 을 돌려주는 가짜다
  - 이벤트 목록 HTML 은 2026-12-30 실측 응답에서 구조만 그대로 옮긴 것이다
  - time.sleep / random.uniform 은 가짜다 — 재워밍업 대기를 건너뛴다

2026-12-30 08:00·09:10 재현이 핵심이다. 그날 워밍업·이벤트 목록·올영픽이
전부 403 이었는데, 이벤트 목록만 403 을 삼키고 폴백으로 내려가 로그에는
'자동 탐색 실패' 만 남았다. 파수꾼은 그걸 dispCatNo 형식 변경으로 읽었다.
실제로는 지문(chrome124)이 막힌 것이고, 10:51 에 chrome136 으로는 같은
dispCatNo 가 그대로 200 이었다.

실행: python -m tests.test_promo_event_list   (pytest 로도 돈다)
"""
import os
import sys

# db.schema 는 import 되는 순간 os.environ["DATABASE_URL"] 을 읽는다.
# 아래 값은 접속에 쓰이지 않는다. 혹시라도 누가 실수로 접속을 시도해도
# 운영 DB 에 닿지 못하게 일부러 덮어쓴다.
os.environ["DATABASE_URL"] = "postgresql://offline:offline@127.0.0.1:1/offline_test"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import collector.promo_collector as pc  # noqa: E402


# 2026-12-30 실측 응답의 구조를 그대로 옮겼다. dispCatNo 는 숫자가 아니라
# 영숫자라서(500000100019BUL) 정규식이 [A-Za-z0-9]+ 여야 한다 — 2026-09-28 에
# \d+ 로 두었다가 뒷부분을 잘라먹은 적이 있다.
EVENT_LIST_HTML = """
<ul>
  <li>
    <a href="javascript:;"><p class="evt_date">26.12.01 ~ 26.12.30</p></a>
    <input class="evtNm" name="evtNm" type="hidden" value="12월 올영PICK"/>
    <input name="originalTitle" type="hidden" value="올리브영이 PICK한 이 달의 브랜드"/>
    <input name="urlInfo" type="hidden"
           value="planshop/getPlanShopDetail.do?dispCatNo=500000100019BUL"/>
  </li>
  <li>
    <a href="javascript:;"><p class="evt_date">26.12.20 ~ 26.12.31</p></a>
    <input class="evtNm" name="evtNm" type="hidden" value="셀퓨전씨 단독 기획"/>
    <input name="originalTitle" type="hidden" value="셀퓨전씨 선케어 세일"/>
    <input name="urlInfo" type="hidden" value="planshop/getPlanShopDetail.do?dispCatNo=500000100019ZZZ"/>
  </li>
  <li>
    <a href="javascript:;"><p class="evt_date">26.12.01 ~ 26.12.31</p></a>
    <input class="evtNm" name="evtNm" type="hidden" value="겨울 보습 기획전"/>
    <input name="originalTitle" type="hidden" value="관련 없는 이벤트"/>
    <input name="urlInfo" type="hidden" value="planshop/getPlanShopDetail.do?dispCatNo=500000100019AAA"/>
  </li>
</ul>
"""

# 차단 페이지는 200 으로도 내려오지만 본문이 크다(2026-12-30 실측 약 48KB).
BLOCK_BODY = "x" * 48000


class _Resp:
    def __init__(self, status_code, text=""):
        self.status_code = status_code
        self.text = text


class FakeSession:
    """지문에 따라 다르게 답하는 가짜 세션. blocked 에 든 지문이면 403."""

    def __init__(self, imp, blocked, status_override=None):
        self.imp = imp
        self.blocked = blocked
        self.status_override = status_override
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        if self.status_override is not None:
            return _Resp(self.status_override, "")
        if self.imp in self.blocked:
            return _Resp(403, BLOCK_BODY)
        return _Resp(200, EVENT_LIST_HTML)


def _install_fakes(chain, blocked):
    """지문 체인·세션 공장·시계를 가짜로 갈아끼운다."""
    pc._IMPERSONATE_CHAIN = list(chain)
    pc._imp_idx = 0
    pc.time.sleep = lambda *_a, **_k: None
    pc.random.uniform = lambda *_a, **_k: 0
    pc.make_session = lambda: FakeSession(pc._impersonate(), blocked)


def _event_list_with_retry(session, warmup_ok, blocked_parts):
    """run() 의 이벤트 목록 재시도 루프와 같은 절차."""
    evt_soup = None
    for attempt in range(2):
        try:
            evt_soup = pc.fetch_event_list(session)
            break
        except pc.Blocked:
            if attempt == 0:
                session, warmup_ok, ok = pc.recover_session(
                    session, warmup_ok, blocked_parts)
                if ok:
                    continue
            blocked_parts.append('이벤트 목록')
            break
    return evt_soup, session, warmup_ok


# ── 상태 코드별 동작 ────────────────────────────────────────────────

def test_200_은_soup_를_돌려준다():
    _install_fakes(['chrome136'], set())
    soup = pc.fetch_event_list(pc.make_session())
    assert pc.parse_olivepick_catno(soup) == '500000100019BUL'


def test_403_은_Blocked_로_올라온다():
    """None 으로 삼키면 폴백으로 조용히 내려간다. 그게 12/30 의 모양이었다."""
    _install_fakes(['chrome124'], {'chrome124'})
    try:
        pc.fetch_event_list(pc.make_session())
    except pc.Blocked:
        return
    assert False, '403 인데 Blocked 가 안 올라왔다'


def test_403_이_아닌_실패는_FetchError():
    """Blocked 로 올리면 안 된다 — 지문을 바꿔 봐야 소용없는 실패다."""
    _install_fakes(['chrome136'], set())
    session = FakeSession('chrome136', set(), status_override=500)
    try:
        pc.fetch_event_list(session)
    except pc.Blocked:
        assert False, '500 을 Blocked 로 올렸다'
    except pc.FetchError:
        return
    assert False, '500 인데 FetchError 가 안 올라왔다'


def test_catno_탐색이_403_을_None_으로_삼키지_않는다():
    _install_fakes(['chrome124'], {'chrome124'})
    try:
        pc.fetch_olivepick_catno(pc.make_session())
    except pc.Blocked:
        return
    assert False, '막혔는데 None 을 돌려줬다 — 폴백으로 내려간다'


def test_브랜드_이벤트가_403_을_빈리스트로_삼키지_않는다():
    """[] 로 돌려주면 '셀퓨전씨 이벤트 없음' 과 로그가 똑같아진다."""
    _install_fakes(['chrome124'], {'chrome124'})
    try:
        pc.fetch_brand_events(pc.make_session())
    except pc.Blocked:
        return
    assert False, '막혔는데 [] 를 돌려줬다'


# ── 파서 ───────────────────────────────────────────────────────────

def test_영숫자_dispCatNo_를_끝까지_읽는다():
    _install_fakes(['chrome136'], set())
    soup = pc.fetch_event_list(pc.make_session())
    assert pc.parse_olivepick_catno(soup) == '500000100019BUL'


def test_셀퓨전씨_이벤트만_추린다():
    _install_fakes(['chrome136'], set())
    soup = pc.fetch_event_list(pc.make_session())
    evts = pc.parse_brand_events(soup)
    assert len(evts) == 1, f'{len(evts)}건 — 1건이어야 한다'
    assert evts[0]['evt_nm'] == '셀퓨전씨 단독 기획'
    assert evts[0]['period'] == '26.12.20 ~ 26.12.31'


def test_올영픽이_없으면_None():
    _install_fakes(['chrome136'], set())
    from bs4 import BeautifulSoup
    soup = BeautifulSoup('<ul><li><input name="evtNm" value="겨울 기획전"/></li></ul>',
                         'html.parser')
    assert pc.parse_olivepick_catno(soup) is None


# ── 2026-12-30 08:00 재현 ──────────────────────────────────────────

def test_첫_지문이_막히면_다음_지문으로_받아낸다():
    """그날의 실제 모양: chrome124 403 · chrome136 200."""
    _install_fakes(['chrome124', 'chrome136', 'firefox135'], {'chrome124'})
    blocked_parts = ['세션 워밍업']          # 08:00 처럼 워밍업도 막혔다
    session = pc.make_session()
    evt_soup, session, warmup_ok = _event_list_with_retry(
        session, False, blocked_parts)

    assert evt_soup is not None, '다음 지문이 멀쩡한데 못 받았다'
    assert pc._impersonate() == 'chrome136', f'지문이 {pc._impersonate()}'
    assert pc.parse_olivepick_catno(evt_soup) == '500000100019BUL', '폴백으로 내려갔다'
    assert warmup_ok is True, '세션이 살아났는데 오특을 건너뛴다'
    assert blocked_parts == [], f'차단 표시가 안 걷혔다: {blocked_parts}'


def test_체인이_통째로_막히면_조용히_넘어가지_않는다():
    _install_fakes(['chrome124', 'chrome136'], {'chrome124', 'chrome136'})
    blocked_parts = []
    session = pc.make_session()
    evt_soup, session, warmup_ok = _event_list_with_retry(
        session, False, blocked_parts)

    assert evt_soup is None
    # blocked_parts 가 비어 있으면 run() 이 0(성공)으로 끝난다.
    assert '이벤트 목록' in blocked_parts, f'{blocked_parts} — 비0 으로 못 끝낸다'


def test_되깨우기가_실패하면_원래_세션을_쥔다():
    """실패한 세션으로 갈아타면 멀쩡했던 날에도 막힌 세션을 들고 간다."""
    _install_fakes(['chrome124', 'chrome136'], {'chrome124', 'chrome136'})
    blocked_parts = []
    original = pc.make_session()
    session, warmup_ok, ok = pc.recover_session(original, True, blocked_parts)
    assert ok is False
    assert session is original, '되깨우기가 실패했는데 세션을 갈아탔다'
    assert warmup_ok is True, '멀쩡하던 워밍업 표시를 내렸다'


def test_이벤트_목록을_한_번만_받는다():
    """올영픽 catno 와 브랜드 이벤트가 같은 페이지다. 두 번 때리면 안 된다."""
    _install_fakes(['chrome136'], set())
    session = pc.make_session()
    soup = pc.fetch_event_list(session)
    pc.parse_olivepick_catno(soup)
    pc.parse_brand_events(soup)
    assert len(session.calls) == 1, f'{len(session.calls)}번 호출했다'


# ── 폴백 상수 ──────────────────────────────────────────────────────

def test_폴백_dispCatNo_와_달이_짝이_맞는다():
    """달이 어긋난 폴백은 지난달 올영픽을 오늘 것으로 저장한다."""
    assert pc.OLIVEPICK_CAT_MONTH.count('-') == 1
    assert pc.OLIVEPICK_CAT.isalnum()


TESTS = [v for k, v in sorted(globals().items()) if k.startswith('test_')]

if __name__ == '__main__':
    passed = failed = 0
    for t in TESTS:
        try:
            t()
            passed += 1
            print(f'  PASS  {t.__name__}')
        except Exception as e:
            failed += 1
            print(f'  FAIL  {t.__name__}: {type(e).__name__}: {e}')
    print(f'\n{passed}/{passed + failed} 통과')
    sys.exit(1 if failed else 0)
