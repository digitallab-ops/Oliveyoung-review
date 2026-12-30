"""promo_collector 이벤트 목록 경로 — 막힌 것과 없는 것을 구별하는지 검증.

전부 가짜(mock)로 돈다. 올리브영도 DB 도 건드리지 않는다.
  - 세션은 지문별로 403/200 을 돌려주는 가짜다
  - 이벤트 목록 HTML 은 2026-12-30 실측 응답에서 구조만 그대로 옮긴 것이다
  - get_conn / init_db / save_items / send_alert / revalidate_vercel 도 가짜다
  - date.today() 를 고정한다 — '매월 1일' 분기와 폴백 만료 분기가 달력에
    따라 켜졌다 꺼졌다 하면 안 된다
  - time.sleep / random.uniform 은 가짜다 — 재워밍업 대기를 건너뛴다

가짜로 바꾼 건 전부 `patched()` 컨텍스트가 원래대로 되돌린다. 안 되돌리면
_IMPERSONATE_CHAIN·_imp_idx 가 다음 테스트로 새어 나가 순서에 따라 결과가
달라진다.

검증은 되도록 run() 을 직접 돌린다. 재시도 절차를 테스트 안에 베껴 두면
run() 이 바뀌어도 테스트는 계속 통과한다 — 그건 아무것도 안 지켜 준다.

2026-12-30 08:00·09:10 재현이 핵심이다. 그날 워밍업·이벤트 목록·올영픽이
전부 403 이었는데, 이벤트 목록만 403 을 삼키고 폴백으로 내려가 로그에는
'자동 탐색 실패' 만 남았다. 파수꾼은 그걸 dispCatNo 형식 변경으로 읽었다.
실제로는 지문(chrome124)이 막힌 것이고, 10:51 에 chrome136 으로는 같은
dispCatNo 가 그대로 200 이었다.

실행: python -m tests.test_promo_event_list   (pytest 로도 돈다)
"""
import contextlib
import io
import os
import re
import sys
from datetime import date as real_date

# db.schema 는 import 되는 순간 os.environ["DATABASE_URL"] 을 읽는다.
# 아래 값은 접속에 쓰이지 않는다. 혹시라도 누가 실수로 접속을 시도해도
# 운영 DB 에 닿지 못하게 일부러 덮어쓴다.
os.environ["DATABASE_URL"] = "postgresql://offline:offline@127.0.0.1:1/offline_test"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import collector.promo_collector as pc  # noqa: E402
import collector.spool as sp  # noqa: E402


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

OLIVEPICK_ITEMS = [
    {'goods_no': f'A{i:012d}', 'name': f'상품{i}', 'category_name': None}
    for i in range(169)
]
HOTDEAL_ITEMS = [
    {'goods_no': f'B{i:012d}', 'name': f'특가{i}', 'category_name': None}
    for i in range(26)
]


class NetworkDown(Exception):
    """FetchError 가 아닌 예외. 타임아웃·ConnectionError 자리다."""


# ── 가짜들 ─────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, status_code, text=""):
        self.status_code = status_code
        self.text = text


class FakeSession:
    """가짜 세션. 막힘은 `state` 를 여러 세션이 나눠 쓰며 흉내 낸다.

    올리브영의 차단은 지문에 걸리기도 하고 그냥 한동안 막다 풀리기도 한다.
    state['warmup_fails'] / state['event_fails'] 는 '앞으로 몇 번 더 403 을
    줄 것인가' 다 — 지문을 바꿔 세션을 다시 여는 과정을 건너뛰지 않으면서
    '나중엔 풀린다' 를 그대로 재현할 수 있다. blocked 는 지문 자체가 막힌
    경우다(그 지문으로는 영영 안 된다).
    """

    def __init__(self, imp, blocked, state,
                 event_status=None, event_raises=None):
        self.imp = imp
        self.blocked = blocked
        self.state = state
        self.event_status = event_status
        self.event_raises = event_raises
        self.calls = []

    def _blocked_now(self, key):
        if self.imp in self.blocked:
            return True
        if self.state.get(key, 0) > 0:
            self.state[key] -= 1
            return True
        return False

    def get(self, url, **kwargs):
        self.calls.append(url)
        if url == pc.EVENT_LIST_URL:
            if self.event_raises is not None:
                raise self.event_raises
            if self.event_status is not None:
                return _Resp(self.event_status, "")
            if self._blocked_now('event_fails'):
                return _Resp(403, BLOCK_BODY)
            return _Resp(200, EVENT_LIST_HTML)
        # 워밍업(오특 메인)
        if self._blocked_now('warmup_fails'):
            return _Resp(403, BLOCK_BODY)
        return _Resp(200, "")

    def event_calls(self):
        return [u for u in self.calls if u == pc.EVENT_LIST_URL]


class FakeCursor:
    """어떤 쿼리에도 같은 모양의 행을 돌려준다.

    _check_olivepick_monthly_refresh(매월 1일 분기)가 collected_at·goods_name·
    is_ours 를 읽으므로 전부 담아 둔다.
    """

    def __init__(self, rows):
        self._rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, *a, **k):
        return None

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class FakeConn:
    """커넥션을 열지 않는다. run() 이 쓰는 모양만 흉내 낸다."""

    def __init__(self, our_goods=('A000000000001',)):
        self.autocommit = True
        self.closed = False
        self._rows = [{'goods_no': g, 'goods_name': f'자사{g}', 'is_ours': True,
                       'collected_at': real_date(2026, 11, 30)}
                      for g in our_goods]

    def cursor(self):
        return FakeCursor(self._rows)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        self.closed = True


def make_fake_date(value):
    class FakeDate:
        @staticmethod
        def today():
            return value
    return FakeDate


@contextlib.contextmanager
def patched(module, **overrides):
    """module 의 속성을 바꾸고, 빠져나갈 때 반드시 되돌린다."""
    missing = object()
    saved = {k: getattr(module, k, missing) for k in overrides}
    try:
        for k, v in overrides.items():
            setattr(module, k, v)
        yield
    finally:
        for k, v in saved.items():
            if v is missing:
                delattr(module, k)
            else:
                setattr(module, k, v)


def run_promo(chain, blocked=(), *, today=real_date(2026, 12, 30),
              warmup_fails=0, event_fails=0,
              event_status=None, event_raises=None,
              olivepick_items=OLIVEPICK_ITEMS, olivepick_raises=None,
              hotdeal=(HOTDEAL_ITEMS, True)):
    """가짜 환경에서 pc.run() 을 끝까지 돌린다.

    (종료코드, 로그, 보낸 알림들, 저장된 것들, 세션들) 을 돌려준다.
    """
    alerts, saved, sessions = [], [], []
    blocked = set(blocked)
    state = {'warmup_fails': warmup_fails, 'event_fails': event_fails}

    def fake_make_session():
        s = FakeSession(pc._impersonate(), blocked, state,
                        event_status=event_status, event_raises=event_raises)
        sessions.append(s)
        return s

    def fake_fetch_olivepick(session, catno=None):
        # 진짜 fetch_olivepick 과 같이 막힌 지문에서는 Blocked 를 올린다.
        # 그냥 상품을 돌려주면 '막혔는데도 저장하더라' 를 못 잡는다.
        if olivepick_raises is not None:
            raise olivepick_raises
        if session.imp in blocked:
            raise pc.Blocked(f'올영픽 HTTP 403 (지문 {session.imp})')
        return list(olivepick_items)

    def fake_save_items(conn, ptype, items, our_goods, today_):
        saved.append((ptype, len(items)))

    conn = FakeConn()
    buf = io.StringIO()
    with patched(pc,
                 _IMPERSONATE_CHAIN=list(chain),
                 _imp_idx=0,
                 make_session=fake_make_session,
                 date=make_fake_date(today),
                 get_conn=lambda: conn,
                 init_db=lambda **k: None,
                 save_items=fake_save_items,
                 send_alert=lambda t: alerts.append(t),
                 revalidate_vercel=lambda: None,
                 fetch_olivepick=fake_fetch_olivepick,
                 fetch_all_hotdeal=lambda *a, **k: hotdeal):
        pc.time.sleep = lambda *_a, **_k: None
        pc.random.uniform = lambda *_a, **_k: 0
        try:
            with contextlib.redirect_stdout(buf):
                code = pc.run()
        finally:
            restore_clock()
    return code, buf.getvalue(), alerts, saved, sessions


# time/random 은 모듈 객체라 patched() 로 되돌리기 어렵다. 원본을 한 번
# 붙들어 두고 테스트가 끝날 때 되돌린다.
_REAL_SLEEP = pc.time.sleep
_REAL_UNIFORM = pc.random.uniform


def restore_clock():
    pc.time.sleep = _REAL_SLEEP
    pc.random.uniform = _REAL_UNIFORM


# ── fetch_event_list 상태 코드별 동작 ──────────────────────────────

def test_200_은_soup_를_돌려준다():
    with patched(pc, _IMPERSONATE_CHAIN=['chrome136'], _imp_idx=0):
        soup = pc.fetch_event_list(FakeSession('chrome136', set(), {}))
    assert pc.parse_olivepick_catno(soup) == '500000100019BUL'


def test_403_은_Blocked_로_올라온다():
    """None 으로 삼키면 폴백으로 조용히 내려간다. 그게 12/30 의 모양이었다."""
    with patched(pc, _IMPERSONATE_CHAIN=['chrome124'], _imp_idx=0):
        try:
            pc.fetch_event_list(FakeSession('chrome124', {'chrome124'}, {}))
        except pc.Blocked:
            return
    assert False, '403 인데 Blocked 가 안 올라왔다'


def test_403_이_아닌_실패는_FetchError():
    """Blocked 로 올리면 안 된다 — 지문을 바꿔 봐야 소용없는 실패다."""
    with patched(pc, _IMPERSONATE_CHAIN=['chrome136'], _imp_idx=0):
        session = FakeSession('chrome136', set(), {}, event_status=500)
        try:
            pc.fetch_event_list(session)
        except pc.Blocked:
            assert False, '500 을 Blocked 로 올렸다'
        except pc.FetchError:
            return
    assert False, '500 인데 FetchError 가 안 올라왔다'


def test_차단_본문은_파서까지_내려가지_않는다():
    """막힌 응답을 파서에 넘기면 안 된다.

    차단 페이지를 파싱하면 올영픽은 None, 브랜드 이벤트는 [] 가 나온다 —
    각각 '폴백으로 내려감' 과 '이벤트 없음' 으로 읽혀 조용히 지나간다.
    fetch_event_list 가 그 앞에서 Blocked 로 끊어야 한다.
    """
    with patched(pc, _IMPERSONATE_CHAIN=['chrome124'], _imp_idx=0):
        session = FakeSession('chrome124', {'chrome124'}, {})
        try:
            pc.fetch_event_list(session)
        except pc.Blocked:
            # 파서에 직접 먹였다면 조용히 넘어갔을 본문인지 확인한다.
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(BLOCK_BODY, 'html.parser')
            assert pc.parse_olivepick_catno(soup) is None
            assert pc.parse_brand_events(soup) == []
            return
    assert False, '차단 본문이 Blocked 없이 통과했다'


# ── 파서 ───────────────────────────────────────────────────────────

def test_영숫자_dispCatNo_를_끝까지_읽는다():
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(EVENT_LIST_HTML, 'html.parser')
    assert pc.parse_olivepick_catno(soup) == '500000100019BUL'


def test_셀퓨전씨_이벤트만_추린다():
    from bs4 import BeautifulSoup
    evts = pc.parse_brand_events(BeautifulSoup(EVENT_LIST_HTML, 'html.parser'))
    assert len(evts) == 1, f'{len(evts)}건 — 1건이어야 한다'
    assert evts[0]['evt_nm'] == '셀퓨전씨 단독 기획'
    assert evts[0]['period'] == '26.12.20 ~ 26.12.31'


def test_올영픽이_없으면_None():
    from bs4 import BeautifulSoup
    soup = BeautifulSoup('<ul><li><input name="evtNm" value="겨울 기획전"/></li></ul>',
                         'html.parser')
    assert pc.parse_olivepick_catno(soup) is None


# ── run() 전체: 2026-12-30 08:00 재현 ──────────────────────────────

def test_run_이벤트_목록이_막히면_지문을_바꿔_받아낸다():
    """이벤트 목록이 403 → 다음 지문으로 되깨워 받아낸다.

    폴백으로 내려가면 안 된다. 폴백이 만료된 달이면 그게 곧 0건이다.
    """
    code, log, alerts, saved, sessions = run_promo(
        ['chrome136', 'chrome133a'], event_fails=1)

    assert code == 0, f'종료코드 {code}\n{log}'
    assert 'dispCatNo 확인: 500000100019BUL' in log, log
    assert 'fallback' not in log, f'폴백으로 내려갔다\n{log}'
    # 지문 전역값은 run_promo 가 빠져나오며 되돌리므로 밖에서 보면 안 된다.
    # 돌린 흔적은 로그와 실제로 열린 세션에 남는다.
    assert '지문을 chrome133a 로 바꿔 세션을 다시 깬다' in log, \
        f'지문을 안 바꿨다\n{log}'
    assert sessions[-1].imp == 'chrome133a', \
        f'마지막 세션 지문이 {sessions[-1].imp}'
    assert ('olivepick', 169) in saved, saved
    assert ('today_deal', 26) in saved, saved


def test_run_08시_재현_세션이_살아나면_오특까지_되살아난다():
    """12/30 08:00 그대로: 워밍업도 이벤트 목록도 막힌 채 시작한다.

    예전엔 여기서 오특을 통째로 건너뛰고 끝났다. 이벤트 목록에서 세션이
    살아나면 앞서 적어 둔 '세션 워밍업' 차단을 거두고 오특도 받아야 한다.
    """
    # 체인 2개 → 첫 warm_session_retry 가 두 번 다 막힌다. 그 뒤 되깨울 때는
    # 풀려 있다(올리브영 차단은 한동안 막다 풀리는 날이 있다).
    code, log, alerts, saved, sessions = run_promo(
        ['chrome136', 'chrome133a'], warmup_fails=2, event_fails=1)

    assert '세션 워밍업 전부 실패' in log, log
    assert '세션이 살아났다. 오특도 다시 받는다' in log, \
        f'세션이 살아났는데 오특을 건너뛴다\n{log}'
    assert ('today_deal', 26) in saved, f'오특을 못 받았다: {saved}'
    assert ('olivepick', 169) in saved, saved
    assert code == 0, f'종료코드 {code} — 다 받았으면 0 이어야 한다\n{log}'


def test_run_체인이_통째로_막히면_exit_7_이고_저장하지_않는다():
    code, log, alerts, saved, sessions = run_promo(
        ['chrome124', 'chrome136'], blocked={'chrome124', 'chrome136'})

    assert code == 7, f'종료코드 {code} — 막힌 날은 7 이어야 한다\n{log}'
    assert '이벤트 목록' in log
    assert any('이벤트 목록 차단' in a for a in alerts), alerts
    assert saved == [], f'막혔는데 저장했다: {saved}'


def test_run_이벤트_목록_500_은_exit_8_이고_지문을_안_돌린다():
    """403 이 아닌 실패는 지문 문제가 아니다. 체인을 돌려 봐야 헛수고다."""
    code, log, alerts, saved, sessions = run_promo(
        ['chrome136', 'chrome133a'], event_status=500)

    assert code == 8, f'종료코드 {code} — 0건은 8 이어야 한다\n{log}'
    assert '이벤트 목록 HTTP 500' in log, log
    assert any('이벤트 목록 조회 실패' in a for a in alerts), alerts
    evt = [u for s in sessions for u in s.event_calls()]
    assert len(evt) == 1, f'500 인데 재시도했다: {len(evt)}회'


def test_run_이벤트_목록_네트워크_예외도_조용히_넘어가지_않는다():
    code, log, alerts, saved, sessions = run_promo(
        ['chrome136'], event_raises=NetworkDown('timeout'))

    assert code == 8, f'종료코드 {code}\n{log}'
    assert '오류: timeout' in log, log
    assert any('이벤트 목록 조회 오류' in a for a in alerts), alerts


def test_run_이벤트_목록을_한_번만_요청한다():
    """올영픽 catno 와 셀퓨전씨 이벤트가 같은 페이지다. 두 번 때리면 안 된다."""
    code, log, alerts, saved, sessions = run_promo(['chrome136'])

    assert code == 0, log
    evt = [u for s in sessions for u in s.event_calls()]
    assert len(evt) == 1, f'getEventList.do 를 {len(evt)}회 호출했다'


def test_run_이벤트_목록을_못_받으면_이벤트_없음으로_찍지_않는다():
    """못 본 것과 없는 것은 다르다."""
    code, log, alerts, saved, sessions = run_promo(
        ['chrome124'], blocked={'chrome124'})

    assert '셀퓨전씨 이벤트 없음' not in log, \
        f'막혔는데 "이벤트 없음" 으로 찍었다\n{log}'
    assert '탐색하지 못했다' in log, log


def test_run_셀퓨전씨_이벤트를_찾으면_알린다():
    code, log, alerts, saved, sessions = run_promo(['chrome136'])

    assert '발견: 셀퓨전씨 단독 기획' in log, log
    assert any('셀퓨전씨 이벤트 발견' in a for a in alerts), alerts


def test_run_폴백이_만료된_달이면_올영픽을_안_받는다():
    """지난달 기획전을 오늘 것으로 저장하느니 0건으로 끝낸다."""
    code, log, alerts, saved, sessions = run_promo(
        ['chrome124', 'chrome136'], blocked={'chrome124', 'chrome136'},
        today=real_date(2027, 1, 5))

    assert code == 7, f'종료코드 {code}\n{log}'
    assert ('olivepick', 169) not in saved, f'만료된 폴백으로 저장했다: {saved}'


def test_run_매월_1일_분기가_켜져도_터지지_않는다():
    """today.day == 1 이면 월 교체 점검이 돈다. 달력 때문에 깨지면 안 된다."""
    code, log, alerts, saved, sessions = run_promo(
        ['chrome136'], today=real_date(2026, 12, 1))

    assert code == 0, f'종료코드 {code}\n{log}'
    assert ('olivepick', 169) in saved, saved


def test_run_전역_지문값이_테스트_밖으로_새지_않는다():
    before_chain = list(pc._IMPERSONATE_CHAIN)
    before_idx = pc._imp_idx
    run_promo(['chrome124', 'chrome136'], blocked={'chrome124'})
    assert pc._IMPERSONATE_CHAIN == before_chain, '지문 체인이 안 돌아왔다'
    assert pc._imp_idx == before_idx, '_imp_idx 가 안 돌아왔다'
    assert pc.time.sleep is _REAL_SLEEP, 'time.sleep 이 가짜로 남았다'
    assert pc.random.uniform is _REAL_UNIFORM, 'random.uniform 이 가짜로 남았다'


# ── spool.collect_promos 회귀 ──────────────────────────────────────

def _run_spool(event_raises=None, *, today=real_date(2026, 12, 30)):
    """spool.collect_promos() 를 가짜 환경에서 돌린다.

    (로그, 보관된 이름들, 올영픽에 쓴 catno 들, 세션) 을 돌려준다.
    """
    written, fetched = [], []
    session = FakeSession('chrome136', set(), {}, event_raises=event_raises)

    def fake_olivepick(s, catno=None):
        fetched.append(catno)
        return list(OLIVEPICK_ITEMS)

    buf = io.StringIO()
    with patched(pc,
                 _IMPERSONATE_CHAIN=['chrome136'], _imp_idx=0,
                 make_session=lambda: session,
                 fetch_olivepick=fake_olivepick,
                 fetch_all_hotdeal=lambda *a, **k: ([], True)), \
         patched(sp, _write=lambda kind, name, payload: written.append(name),
                 date=make_fake_date(today)):
        with contextlib.redirect_stdout(buf):
            sp.collect_promos()
    return buf.getvalue(), written, fetched, session


def test_spool_자동탐색이_막혀도_같은달_폴백으로_올영픽을_받는다():
    log, written, fetched, session = _run_spool(
        pc.Blocked('이벤트 목록 HTTP 403'))
    assert fetched == [pc.OLIVEPICK_CAT], f'폴백을 안 썼다: {fetched}\n{log}'
    assert any('olivepick' in w for w in written), f'{written}\n{log}'


def test_spool_네트워크_예외에도_같은달_폴백이_살아_있다():
    """회귀 방지.

    예전 fetch_olivepick_catno 는 안에서 except Exception 으로 타임아웃까지
    삼키고 None 을 돌려줬고, spool 은 같은 달 폴백으로 올영픽을 이어 받았다.
    지금은 예외가 그대로 올라온다 — spool 이 FetchError 만 좁게 잡으면
    타임아웃·ConnectionError 에 폴백도 올영픽 수집도 통째로 날아간다.
    순위·프로모션은 지나가면 영영 못 되찾는다. 망이 한 번 흔들렸다고 그
    시각을 버리면 안 된다.
    """
    log, written, fetched, session = _run_spool(NetworkDown('ConnectionError'))
    assert fetched == [pc.OLIVEPICK_CAT], \
        f'네트워크 예외에 폴백이 날아갔다: {fetched}\n{log}'
    assert any('olivepick' in w for w in written), f'{written}\n{log}'
    assert '올영픽 실패' not in log, f'바깥 except 로 빠졌다\n{log}'


def test_spool_폴백이_만료된_달이면_받지_않는다():
    log, written, fetched, session = _run_spool(
        NetworkDown('ConnectionError'), today=real_date(2027, 1, 5))
    assert fetched == [], f'만료된 폴백을 썼다: {fetched}\n{log}'
    assert written == [], written


def test_spool_이벤트_목록을_한_번만_요청한다():
    """올영픽 catno 와 셀퓨전씨 이벤트가 같은 페이지다."""
    log, written, fetched, session = _run_spool()
    assert len(session.event_calls()) == 1, \
        f'getEventList.do 를 {len(session.event_calls())}회 호출했다\n{log}'


def test_spool_정상이면_올영픽과_브랜드_이벤트를_둘_다_보관한다():
    log, written, fetched, session = _run_spool()
    assert fetched == ['500000100019BUL'], f'{fetched}\n{log}'
    assert any('olivepick' in w for w in written), f'{written}\n{log}'
    assert any('brandevents' in w for w in written), f'{written}\n{log}'


def test_spool_이벤트_목록을_못_받으면_브랜드_이벤트를_없음으로_넘기지_않는다():
    log, written, fetched, session = _run_spool(NetworkDown('ConnectionError'))
    assert '브랜드 이벤트 건너뜀' in log, log
    assert not any('brandevents' in w for w in written), \
        f'못 받았는데 보관했다: {written}'



# ── 폴백 상수 ──────────────────────────────────────────────────────

def test_폴백_dispCatNo_와_달이_짝이_맞는다():
    """달이 어긋난 폴백은 지난달 올영픽을 오늘 것으로 저장한다."""
    assert re.fullmatch(r'\d{4}-(0[1-9]|1[0-2])', pc.OLIVEPICK_CAT_MONTH), \
        f'YYYY-MM 이 아니다: {pc.OLIVEPICK_CAT_MONTH!r}'
    assert re.fullmatch(r'[A-Za-z0-9]+', pc.OLIVEPICK_CAT), \
        f'dispCatNo 형식이 아니다: {pc.OLIVEPICK_CAT!r}'
    # 코드가 쓰는 비교와 같은 모양이어야 한다 (today.strftime('%Y-%m')).
    assert real_date(2026, 12, 30).strftime('%Y-%m') == '2026-12'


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
        finally:
            restore_clock()
    print(f'\n{passed}/{passed + failed} 통과')
    sys.exit(1 if failed else 0)
