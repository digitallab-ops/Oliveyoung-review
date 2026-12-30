"""competitor_pipeline 의 종료 코드와 도장(reviews_fetched_at) 분기 검증.

전부 가짜(mock)로 돈다. 올리브영도 DB 도 건드리지 않는다.
  - fetch_new_review_ids / fetch_review_detail / revalidate_vercel 은 가짜로 바꾼다
  - get_conn / init_db / insert_review 도 가짜다 — 커넥션을 열지 않는다
  - time 은 가짜 시계다. sleep 이 시간을 '건너뛴다'

실행: python -m tests.test_competitor_pipeline   (pytest 로도 돈다)
"""
import os
import sys

# db.schema 는 import 되는 순간 os.environ["DATABASE_URL"] 을 읽는다.
# 아래 값은 접속에 쓰이지 않는다(get_conn 을 통째로 갈아끼운다). 혹시라도
# 누가 실수로 접속을 시도해도 운영 DB 에 닿지 못하게 일부러 덮어쓴다.
os.environ["DATABASE_URL"] = "postgresql://offline:offline@127.0.0.1:1/offline_test"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from collector import competitor_pipeline as CP  # noqa: E402
from collector import pipeline as P  # noqa: E402


# ---------------------------------------------------------------- 가짜 부품

class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        if "UPDATE products SET reviews_fetched_at" in sql:
            self.conn.stamped.append(params[0])
        else:
            self._rows = list(self.conn.targets)

    def fetchall(self):
        return self._rows

    def close(self):
        pass


class FakeConn:
    def __init__(self, targets):
        self.targets = targets
        self.stamped = []
        self.autocommit = False
        self.closed = False

    def cursor(self, *a, **kw):
        return FakeCursor(self)

    def close(self):
        self.closed = True


class FakeClock:
    """sleep 이 시간을 건너뛰는 시계. 테스트가 실제로 기다리지 않게 한다."""

    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds

    def advance(self, seconds):
        self.t += seconds


# 정렬 3개가 각각 어떻게 끝났는지를 흉내 낸 결과들.
#   ok_sorts      200 을 받은 정렬 수
#   blocked_sorts 첫 페이지부터 429/무응답이라 전멸로 센 정렬 수
#   cut_sorts     받다가 중간에 끊긴 정렬 수
#   rows_seen     서버가 돌려준 리뷰 행 수 (기존 포함)
OUTCOMES = {
    # 정상 — 신규 리뷰를 준다
    "ok_new":        dict(ids=5,  ok=3, blocked=0, cut=0, rows=60, secs=30),
    # 정상 — 행은 오는데 전부 이미 가진 리뷰다 ('더 볼 게 없다')
    "no_new":        dict(ids=0,  ok=3, blocked=0, cut=0, rows=60, secs=20),
    # 완전 차단 — 3개 정렬 전부 429/무응답. 상품당 약 48초가 든다.
    "hard_block":    dict(ids=0,  ok=0, blocked=3, cut=0, rows=0,  secs=48),
    # 부분 차단 — 2개 정렬만 막혔다. 열린 정렬은 기존 리뷰만 줬다.
    "partial_block": dict(ids=0,  ok=1, blocked=2, cut=0, rows=40, secs=35),
    # 요청 오류 — 예외로 끊겨 차단으로도 안 세어진 정렬이 있다
    "sort_error":    dict(ids=0,  ok=2, blocked=0, cut=0, rows=40, secs=25),
    # 받다 만 정렬 — 1페이지는 200 이었는데 2페이지에서 429 로 끊겼다
    "cut_sort":      dict(ids=0,  ok=3, blocked=0, cut=1, rows=50, secs=30),
    # 소프트 차단 — 3개 정렬 전부 200 인데 목록이 비어서 온다
    "soft_block":    dict(ids=0,  ok=3, blocked=0, cut=0, rows=0,  secs=15),
    # 리뷰가 정말 0개인 상품 — 소프트 차단과 응답이 똑같이 생겼다
    "really_empty":  dict(ids=0,  ok=3, blocked=0, cut=0, rows=0,  secs=15),
}


def _install(monkey_targets, script, clock=None):
    """가짜 부품을 끼우고 (conn, clock) 을 돌려준다.

    script: 상품 순서대로의 OUTCOMES 키 목록.
    """
    clock = clock or FakeClock()
    conn = FakeConn(monkey_targets)
    seq = iter(script)
    next_id = [900000]

    def fake_fetch(goods_no, existing_ids, size=50, max_ids=None):
        kind = next(seq)
        o = OUTCOMES[kind]
        clock.advance(o["secs"])
        P._LAST_FETCH_BLOCKED = (o["blocked"] == 3)
        P._LAST_FETCH_STATUS = {
            "sorts": 3,
            "ok_sorts": o["ok"],
            "blocked_sorts": o["blocked"],
            "cut_sorts": o["cut"],
            "rows_seen": o["rows"],
        }
        ids = []
        for _ in range(o["ids"]):
            next_id[0] += 1
            ids.append(next_id[0])
        return ids

    CP.get_conn = lambda *a, **kw: conn
    CP.init_db = lambda *a, **kw: None
    CP.get_existing_review_ids = lambda *a, **kw: set()
    CP.insert_review = lambda *a, **kw: True
    CP.fetch_new_review_ids = fake_fetch
    CP.fetch_review_detail = lambda rid: {"review_id": rid}
    CP.revalidate_vercel = lambda *a, **kw: None
    CP.time = clock
    CP.random = type("R", (), {"uniform": staticmethod(lambda a, b: 0.0)})()
    P.set_min_interval = lambda *a, **kw: None
    return conn, clock


def _targets(n, have=0):
    return [{"goods_no": f"A{i:04d}", "goods_name": f"상품{i}", "have": have}
            for i in range(n)]


def _run(script, n=None, minutes=0, limit=0, have=0):
    n = n if n is not None else len(script)
    conn, clock = _install(_targets(n, have), script)
    code = CP.run(minutes=minutes, limit=limit)
    return code, conn


# ------------------------------------------------------------------- (1) 종료 코드

def test_full_block_aborts_with_failure_code():
    """3연속 전멸 -> 중단. exit 0 이면 슬랙에 'OK 완료' 가 간다."""
    code, conn = _run(["hard_block"] * 5, n=5)
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == []


def test_full_block_cut_by_deadline_still_fails():
    """완전 차단인데 시간 분기가 중단 판정(3연속)보다 먼저 걸리는 길.

    상품 하나가 전멸하는 데 48초 -> 1분짜리 run 은 2개째에서 시간이 끝난다.
    고치기 전에는 여기서 return 0 이었다.
    """
    code, conn = _run(["hard_block"] * 5, n=5, minutes=1)
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == []


def test_block_below_streak_threshold_still_fails():
    """3연속에 못 닿고 목록이 먼저 끝난 run. 중단 판정에 안 걸려도
    받은 게 없으면 실패다."""
    code, _ = _run(["hard_block"] * 2, n=2, limit=1)
    assert code == CP.EXIT_BLOCKED, code


def test_normal_run_out_of_time_is_success():
    """정상적으로 받다가 시간을 다 쓴 run 은 실패가 아니다."""
    code, conn = _run(["ok_new"] * 5, n=5, minutes=1)
    assert code == 0, code


def test_partial_recovery_is_success():
    """앞에서 막혔다가 풀린 run. 받은 게 있으면 성공이다."""
    code, _ = _run(["hard_block", "hard_block", "ok_new", "no_new"], n=4)
    assert code == 0, code


def test_soft_block_run_fails():
    """3개 정렬 전부 200 + 빈 목록만 받은 run. 중단 판정에 안 걸린다."""
    code, conn = _run(["soft_block"] * 4, n=4)
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == []


def test_all_partial_block_fails():
    """손댄 상품이 전부 부분 차단이면 확정이 하나도 없다."""
    code, conn = _run(["partial_block"] * 3, n=3)
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == []


def test_no_targets_is_success():
    conn, _ = _install([], [])
    assert CP.run() == 0


# ------------------------------------------------------------------- (2) 도장

def test_no_new_with_rows_is_stamped():
    """행은 왔는데 신규가 없다 = 확정된 '더 볼 게 없다'. 찍는다."""
    code, conn = _run(["no_new", "ok_new"], n=2)
    assert code == 0, code
    assert conn.stamped == ["A0000"], conn.stamped


def test_partial_block_is_not_stamped():
    """일부 정렬만 429 — 반쪽만 받은 결과에는 찍지 않는다."""
    code, conn = _run(["partial_block", "ok_new"], n=2)
    assert code == 0, code
    assert conn.stamped == [], conn.stamped


def test_cut_sort_is_not_stamped():
    """1페이지는 받고 2페이지에서 끊긴 정렬이 있다. 다 본 게 아니다."""
    code, conn = _run(["cut_sort", "ok_new"], n=2)
    assert code == 0, code
    assert conn.stamped == [], conn.stamped


def test_sort_error_is_not_stamped():
    """예외로 끊긴 정렬이 있어도 확정이 아니다."""
    code, conn = _run(["sort_error", "ok_new"], n=2)
    assert code == 0, code
    assert conn.stamped == [], conn.stamped


def test_soft_block_is_not_stamped():
    """소프트 차단. 이 run 은 리뷰 행을 한 개도 못 받았다 -> 보류."""
    code, conn = _run(["soft_block", "soft_block"], n=2)
    assert conn.stamped == [], conn.stamped


def test_really_empty_product_is_stamped_at_end():
    """리뷰가 정말 0개인 상품.

    대상 정렬이 '적게 가진 것부터'라 0개 상품이 맨 앞에 온다. 그 시점엔
    소프트 차단과 구분할 증거가 없어 판정을 미뤘다가, 같은 run 의 다른
    상품이 리뷰 행을 받아 오면 '리뷰 없음'으로 확정한다.
    이게 없으면 그 상품을 매 run 마다 다시 훑는다.
    """
    code, conn = _run(["really_empty", "ok_new"], n=2)
    assert code == 0, code
    assert conn.stamped == ["A0000"], conn.stamped


def test_reaching_target_is_stamped():
    """목표(150)를 채운 상품은 그대로 찍는다."""
    code, conn = _run(["ok_new"], n=1, have=CP.MAX_REVIEWS_PER_PRODUCT - 5)
    assert code == 0, code
    assert conn.stamped == ["A0000"], conn.stamped


def test_blocked_run_stamps_nothing_even_with_empty_products():
    """차단과 '빈 목록'이 섞인 run. 리뷰 행을 한 개도 못 받았으니 전부 보류."""
    code, conn = _run(["really_empty", "hard_block", "hard_block", "hard_block"], n=4)
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == [], conn.stamped


def test_empty_product_before_a_block_is_not_stamped():
    """앞에서는 정상으로 받았지만 run 이 차단으로 접혔다.

    빈 목록을 본 그 시점이 이미 막히기 시작한 때였을 수 있다. 미뤄 둔
    판정은 버리고 다음 run 이 다시 본다.
    """
    code, conn = _run(["ok_new", "really_empty",
                       "hard_block", "hard_block", "hard_block"], n=5)
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == [], conn.stamped


# ------------------------------------------- fetch_new_review_ids 의 상태 보고

class FakeRes:
    def __init__(self, status_code, reviews=None, has_next=False):
        self.status_code = status_code
        self._reviews = reviews or []
        self._has_next = has_next

    def json(self):
        return {"data": {"goodsReviewList": self._reviews,
                         "hasNext": self._has_next}}


def _fetch_with(responses):
    """정렬 순서대로 응답을 돌려주는 가짜 네트워크."""
    seq = iter(responses)
    orig_req, orig_sleep = P.cf_request_with_retries, P.time.sleep
    P.cf_request_with_retries = lambda *a, **kw: next(seq)
    P.time.sleep = lambda *a, **kw: None
    try:
        return P.fetch_new_review_ids("G1", set())
    finally:
        P.cf_request_with_retries = orig_req
        P.time.sleep = orig_sleep


def test_status_all_blocked():
    _fetch_with([FakeRes(429)] * 3)
    assert P._LAST_FETCH_BLOCKED is True
    assert P._LAST_FETCH_STATUS == {"sorts": 3, "ok_sorts": 0, "blocked_sorts": 3,
                                    "cut_sorts": 0, "rows_seen": 0}


def test_status_partial_block():
    rows = [{"reviewId": 1}, {"reviewId": 2}]
    ids = _fetch_with([FakeRes(429), FakeRes(200, rows), FakeRes(200, rows)])
    assert P._LAST_FETCH_BLOCKED is False      # 전멸이 아니라서 안 잡힌다
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 1
    assert P._LAST_FETCH_STATUS["ok_sorts"] == 2
    assert P._LAST_FETCH_STATUS["rows_seen"] == 4
    assert sorted(ids) == [1, 2]


def test_status_cut_mid_pagination():
    """첫 페이지는 200, 다음 페이지에서 429. 차단으로는 안 세지만 받다 말았다."""
    rows = [{"reviewId": 1}]
    _fetch_with([FakeRes(200, rows, has_next=True), FakeRes(429),
                 FakeRes(200, rows), FakeRes(200, rows)])
    assert P._LAST_FETCH_BLOCKED is False
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 0
    assert P._LAST_FETCH_STATUS["cut_sorts"] == 1
    assert P._LAST_FETCH_STATUS["ok_sorts"] == 3


def test_status_soft_block():
    _fetch_with([FakeRes(200, [])] * 3)
    assert P._LAST_FETCH_BLOCKED is False
    assert P._LAST_FETCH_STATUS == {"sorts": 3, "ok_sorts": 3, "blocked_sorts": 0,
                                    "cut_sorts": 0, "rows_seen": 0}


def test_status_no_new_but_rows_came():
    rows = [{"reviewId": 7}]
    seq = iter([FakeRes(200, rows)] * 3)
    orig_req, orig_sleep = P.cf_request_with_retries, P.time.sleep
    P.cf_request_with_retries = lambda *a, **kw: next(seq)
    P.time.sleep = lambda *a, **kw: None
    try:
        ids = P.fetch_new_review_ids("G1", {7})   # 이미 가진 리뷰
    finally:
        P.cf_request_with_retries = orig_req
        P.time.sleep = orig_sleep
    assert ids == []
    assert P._LAST_FETCH_STATUS["rows_seen"] == 3   # 행은 왔다
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 0


if __name__ == "__main__":
    import io
    import contextlib

    fns = [(n, f) for n, f in sorted(globals().items())
           if n.startswith("test_") and callable(f)]
    failed = 0
    for name, fn in fns:
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                fn()
            print(f"  PASS  {name}")
        except AssertionError as e:
            failed += 1
            print(f"  FAIL  {name}: {e}")
            print("\n".join("        | " + ln for ln in
                            buf.getvalue().splitlines()[-12:]))
        except Exception as e:
            failed += 1
            print(f"  ERROR {name}: {type(e).__name__}: {e}")
    print(f"\n{len(fns) - failed}/{len(fns)} passed, {failed} failed")
    sys.exit(1 if failed else 0)
