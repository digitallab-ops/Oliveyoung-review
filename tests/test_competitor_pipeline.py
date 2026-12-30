"""competitor_pipeline 의 종료 코드와 도장(reviews_fetched_at) 분기 검증.

전부 가짜(mock)로 돈다. 올리브영도 DB 도 건드리지 않는다.
  - fetch_new_review_ids / fetch_review_detail / revalidate_vercel 은 가짜로 바꾼다
  - get_conn / init_db / insert_review 도 가짜다 — 커넥션을 열지 않는다
  - time 은 가짜 시계다. sleep 이 시간을 '건너뛴다'
  - 뒤쪽 fetch_new_review_ids 검증은 cf_request_with_retries 를 가짜로 바꾼다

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
        elif "SELECT goods_no FROM reviews" in sql:
            # _site_serves_reviews 가 고를 '대조 상품' 후보
            self._rows = [{"goods_no": g} for g in self.conn.probe_candidates]
        else:
            self._rows = list(self.conn.targets)

    def fetchall(self):
        return self._rows

    def close(self):
        pass


class FakeConn:
    def __init__(self, targets, probe_candidates=("PROBE",)):
        self.targets = targets
        self.stamped = []
        self.autocommit = False
        self.closed = False
        self.probe_candidates = list(probe_candidates)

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


# fetch_new_review_ids 가 남기는 _LAST_FETCH_STATUS 를 흉내 낸 결과들.
#   ok      리뷰 응답다운 응답을 받은 정렬 수
#   blocked 첫 페이지부터 막혀 '전멸'로 센 정렬 수
#   cut     받다가 중간에 끊긴 정렬 수
#   rows    서버가 돌려준 리뷰 행 수 (기존 포함)
OUTCOMES = {
    # 정상 — 신규 리뷰를 준다
    "ok_new":        dict(ids=5,  ok=3, blocked=0, cut=0, rows=60, secs=30),
    # 정상 — 행은 오는데 전부 이미 가진 리뷰다 ('더 볼 게 없다')
    "no_new":        dict(ids=0,  ok=3, blocked=0, cut=0, rows=60, secs=20),
    # 완전 차단 — 3개 정렬 전부 429/무응답. 상품당 약 48초가 든다.
    "hard_block":    dict(ids=0,  ok=0, blocked=3, cut=0, rows=0,  secs=48),
    # 소프트 차단 — 200 인데 리뷰 응답이 아니다(오류 JSON·차단 페이지).
    # fetch_new_review_ids 가 봉투를 확인해 '전멸'로 센다. 그래서 완전 차단과
    # 같은 모양으로 올라온다 (아래 fetch 쪽 검증 참고).
    "soft_block":    dict(ids=0,  ok=0, blocked=3, cut=0, rows=0,  secs=15),
    # 부분 차단 — 2개 정렬만 막혔다. 열린 정렬은 기존 리뷰만 줬다.
    "partial_block": dict(ids=0,  ok=1, blocked=2, cut=0, rows=40, secs=35),
    # 부분 차단인데 열린 정렬이 신규를 준 경우
    "partial_new":   dict(ids=5,  ok=1, blocked=2, cut=0, rows=40, secs=35),
    # 요청 오류 — 예외로 끊겨 차단으로도 안 세어진 정렬이 있다
    "sort_error":    dict(ids=0,  ok=2, blocked=0, cut=0, rows=40, secs=25),
    # 받다 만 정렬 — 1페이지는 받았는데 2페이지에서 끊겼다
    "cut_sort":      dict(ids=0,  ok=3, blocked=0, cut=1, rows=50, secs=30),
    # 리뷰가 정말 0개인 상품 — 3개 정렬이 전부 멀쩡한 봉투로 빈 목록을 줬다
    "really_empty":  dict(ids=0,  ok=3, blocked=0, cut=0, rows=0,  secs=15),
}


def _install(targets, script, clock=None, detail=True,
             probe="ok_new", probe_candidates=("PROBE",)):
    """가짜 부품을 끼우고 (conn, clock) 을 돌려준다.

    script: 상품 순서대로의 OUTCOMES 키 목록.
    detail: False 면 리뷰 상세 요청이 전부 실패한다.
    probe: 대조 상품(_site_serves_reviews) 이 받을 응답의 OUTCOMES 키.
    probe_candidates: 대조로 쓸 상품 목록. 비우면 '물어볼 상품이 없다'.
    """
    clock = clock or FakeClock()
    conn = FakeConn(targets, probe_candidates)
    seq = iter(script)
    next_id = [900000]
    conn.probed = []

    def fake_fetch(goods_no, existing_ids, size=50, max_ids=None):
        if goods_no in conn.probe_candidates:
            conn.probed.append(goods_no)
            o = OUTCOMES[probe]
        else:
            o = OUTCOMES[next(seq)]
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
    CP.fetch_review_detail = (lambda rid: {"review_id": rid}) if detail else (lambda rid: None)
    CP.revalidate_vercel = lambda *a, **kw: None
    CP.time = clock
    CP.random = type("R", (), {
        "uniform": staticmethod(lambda a, b: 0.0),
        "choice": staticmethod(lambda xs: xs[0]),
    })()
    P.set_min_interval = lambda *a, **kw: None
    return conn, clock


def _targets(n, have=0, haves=None):
    """haves 를 주면 상품별 보유량을 따로 준다."""
    return [{"goods_no": f"A{i:04d}", "goods_name": f"상품{i}",
             "have": haves[i] if haves else have}
            for i in range(n)]


def _run(script, n=None, minutes=0, limit=0, have=0, haves=None, detail=True,
         probe="ok_new", probe_candidates=("PROBE",)):
    n = n if n is not None else len(script)
    conn, clock = _install(_targets(n, have, haves), script, detail=detail,
                           probe=probe, probe_candidates=probe_candidates)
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
    """200 으로 온 오류 JSON 만 받은 run. 봉투 검사로 차단이 된다."""
    code, conn = _run(["soft_block"] * 4, n=4)
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == []


def test_all_partial_block_without_new_fails():
    """손댄 상품이 전부 부분 차단이고 저장한 것도 없으면 실패다."""
    code, conn = _run(["partial_block"] * 3, n=3)
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == []


def test_partial_block_that_saved_reviews_is_success():
    """반쪽 응답이었어도 리뷰가 들어왔으면 그 run 은 일을 한 것이다."""
    code, conn = _run(["partial_new"] * 2, n=2)
    assert code == 0, code
    assert conn.stamped == [], conn.stamped


def test_only_empty_products_run_is_success():
    """손댄 상품이 전부 '리뷰 0개'인 run.

    고치기 전에는 7 로 끝나고 아무것도 안 찍혀, 다음 run 이 같은 상품을
    처음부터 다시 훑었다(대상 정렬이 '적게 가진 것부터'라 늘 맨 앞이다).
    사이트가 제대로 답해 준 결과이므로 성공이고, 찍어서 넘어간다.
    """
    code, conn = _run(["really_empty"] * 4, n=4)
    assert code == 0, code
    assert conn.stamped == ["A0000", "A0001", "A0002", "A0003"], conn.stamped


def test_all_details_fail_is_failure():
    """리뷰 ID 는 받았는데 상세를 한 건도 못 받았다. 상세가 막힌 것이다."""
    code, conn = _run(["ok_new"] * 2, n=2, detail=False)
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == [], conn.stamped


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
    """200 으로 온 오류 JSON. 봉투 검사에서 차단으로 잡혀 안 찍힌다."""
    code, conn = _run(["ok_new", "soft_block"], n=2)
    assert conn.stamped == [], conn.stamped


def test_empty_after_a_normal_product_is_judged_on_its_own():
    """정상으로 받은 상품 '뒤' 라는 사실은 판단 근거가 아니다.

    보유분이 있는데 사이트가 3개 정렬 모두 리뷰 0개라고 하면 앞뒤가 안 맞는다
    — 앞 상품이 정상이었든 아니든 찍지 않는다.
    """
    code, conn = _run(["ok_new", "really_empty"], n=2, haves=[0, 40])
    assert conn.stamped == [], conn.stamped


def test_really_empty_product_is_stamped_on_its_own():
    """보유 0개 + 3개 정렬 전부 '리뷰 없음'. 다른 상품을 보지 않고 찍는다."""
    code, conn = _run(["really_empty"], n=1)
    assert code == 0, code
    assert conn.stamped == ["A0000"], conn.stamped


def test_reaching_target_is_stamped():
    """목표(150)를 채운 상품은 그대로 찍는다."""
    code, conn = _run(["ok_new"], n=1, have=CP.MAX_REVIEWS_PER_PRODUCT - 5)
    assert code == 0, code
    assert conn.stamped == ["A0000"], conn.stamped


def test_reaching_target_under_partial_block_is_not_stamped():
    """반쪽 응답으로 목표를 채웠다. 막힌 정렬의 리뷰는 아직 못 봤다."""
    code, conn = _run(["partial_new"], n=1, have=CP.MAX_REVIEWS_PER_PRODUCT - 5)
    assert conn.stamped == [], conn.stamped


def test_blocked_products_are_never_stamped():
    """차단당한 상품에는 어떤 경우에도 안 찍는다."""
    code, conn = _run(["hard_block"] * 3, n=3)
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == [], conn.stamped


# ------------------------------------------------------- (3) 빈 목록 대조 확인

def test_empty_products_are_stamped_after_the_probe_answers():
    """리뷰가 정말 0개인 상품만 본 run.

    대조 상품이 리뷰를 정상으로 돌려주면 빈 목록은 진짜 답이다. 찍고 넘어간다.
    찍지 않으면 대상 정렬이 '적게 가진 것부터'라 매 run 마다 같은 자리를
    다시 훑고 뒤 상품 차례가 오지 않는다.
    """
    code, conn = _run(["really_empty"] * 3, n=3, probe="ok_new")
    assert code == 0, code
    assert conn.stamped == ["A0000", "A0001", "A0002"], conn.stamped
    assert conn.probed == ["PROBE"], conn.probed      # run 당 한 번만 묻는다


def test_empty_everywhere_with_empty_probe_is_a_soft_block():
    """전 상품이 200 + 봉투 멀쩡한 빈 목록. 리뷰를 수백 건 가진 대조 상품까지
    빈 목록으로 온다 — 상품이 그런 게 아니라 사이트가 그런 것이다.

    고치기 전에는 보유 0개 상품마다 도장이 찍히고 exit 0 으로 끝나,
    슬랙에 "OK 완료 | 신규 0개" 가 가고 그 상품들이 14일 동안 빠졌다.
    """
    code, conn = _run(["really_empty"] * 4, n=4, probe="really_empty")
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == [], conn.stamped


def test_soft_block_cut_by_deadline_is_still_caught():
    """시간 상한으로 먼저 접힌 run 도 같다. 접혔다고 판정을 건너뛰지 않는다."""
    code, conn = _run(["really_empty"] * 8, n=8, minutes=1, probe="really_empty")
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == [], conn.stamped


def test_empty_products_stamped_even_when_run_ran_out_of_time():
    """시간이 모자라 접힌 run 이어도, 사이트가 정상이면 본 만큼은 확정한다."""
    code, conn = _run(["really_empty"] * 8, n=8, minutes=1, probe="ok_new")
    assert code == 0, code
    assert conn.stamped, conn.stamped


def test_pending_is_dropped_when_the_run_ends_blocked():
    """앞에서 빈 목록을 보고 뒤에서 429 로 접힌 run.

    앞쪽이 정상으로 보였다는 사실만으로는 부족하다 — 빈 목록을 본 그 시점이
    이미 막히기 시작한 때였을 수 있다. 대조도 묻지 않고 그대로 버린다.
    """
    code, conn = _run(["really_empty", "really_empty"] + ["hard_block"] * 3, n=5)
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == [], conn.stamped
    assert conn.probed == [], conn.probed


def test_pending_is_dropped_when_every_detail_request_failed():
    """상세 엔드포인트가 막힌 run 도 차단이다. 미뤄 둔 판정을 확정하지 않는다."""
    code, conn = _run(["really_empty", "ok_new"], n=2, detail=False)
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == [], conn.stamped
    assert conn.probed == [], conn.probed


def test_probe_is_skipped_when_nothing_was_pending():
    """빈 목록이 없었으면 대조 요청도 보내지 않는다. 공짜가 아니다."""
    code, conn = _run(["no_new", "ok_new"], n=2)
    assert code == 0, code
    assert conn.probed == [], conn.probed


def test_without_a_probe_product_nothing_is_stamped():
    """대조할 상품이 없다(리뷰가 한 건도 없는 DB). 확인 못 했으니 안 찍는다.
    다만 차단이라는 증거도 없으므로 실패로 보지는 않는다."""
    code, conn = _run(["really_empty"] * 2, n=2, probe_candidates=())
    assert code == 0, code
    assert conn.stamped == [], conn.stamped


def test_held_reviews_contradicting_empty_needs_no_probe():
    """보유분이 있는데 사이트가 리뷰 0개라고 한다. 그 상품 응답만으로 결론이
    나므로 대조까지 가지 않는다."""
    code, conn = _run(["really_empty"], n=1, haves=[40])
    assert code == CP.EXIT_BLOCKED, code
    assert conn.stamped == [], conn.stamped
    assert conn.probed == [], conn.probed


# ------------------------------------------- fetch_new_review_ids 의 봉투 검사

class FakeRes:
    """body 를 주면 그대로 돌려주고, raises 를 주면 json() 이 터진다."""

    def __init__(self, status_code, reviews=None, has_next=False,
                 body=None, raises=None):
        self.status_code = status_code
        self._body = body
        self._raises = raises
        if body is None and raises is None:
            self._body = {"data": {"goodsReviewList": reviews or [],
                                   "hasNext": has_next}}

    def json(self):
        if self._raises:
            raise self._raises
        return self._body


def _fetch_with(responses, existing=None):
    """정렬 순서대로 응답을 돌려주는 가짜 네트워크."""
    seq = iter(responses)
    orig_req, orig_sleep = P.cf_request_with_retries, P.time.sleep
    P.cf_request_with_retries = lambda *a, **kw: next(seq)
    P.time.sleep = lambda *a, **kw: None
    try:
        return P.fetch_new_review_ids("G1", existing or set())
    finally:
        P.cf_request_with_retries = orig_req
        P.time.sleep = orig_sleep


ROWS = [{"reviewId": 1}, {"reviewId": 2}]


def test_status_all_blocked():
    _fetch_with([FakeRes(429)] * 3)
    assert P._LAST_FETCH_BLOCKED is True
    assert P._LAST_FETCH_STATUS == {"sorts": 3, "ok_sorts": 0, "blocked_sorts": 3,
                                    "cut_sorts": 0, "rows_seen": 0}


def test_status_partial_block():
    ids = _fetch_with([FakeRes(429), FakeRes(200, ROWS), FakeRes(200, ROWS)])
    assert P._LAST_FETCH_BLOCKED is False      # 전멸이 아니라서 안 잡힌다
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 1
    assert P._LAST_FETCH_STATUS["ok_sorts"] == 2
    assert P._LAST_FETCH_STATUS["rows_seen"] == 4
    assert sorted(ids) == [1, 2]


def test_status_valid_empty_is_a_real_answer():
    """봉투가 멀쩡한 빈 목록은 '리뷰가 없다'는 답이다. 차단이 아니다."""
    _fetch_with([FakeRes(200, [])] * 3)
    assert P._LAST_FETCH_BLOCKED is False
    assert P._LAST_FETCH_STATUS == {"sorts": 3, "ok_sorts": 3, "blocked_sorts": 0,
                                    "cut_sorts": 0, "rows_seen": 0}


def test_status_error_json_is_blocked():
    """200 인데 리뷰 응답이 아니다. 예전엔 '리뷰 없음'으로 읽혀 도장이 찍혔다."""
    err = {"status": "ERROR", "message": "일시적인 오류입니다"}
    _fetch_with([FakeRes(200, body=err)] * 3)
    assert P._LAST_FETCH_BLOCKED is True
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 3
    assert P._LAST_FETCH_STATUS["ok_sorts"] == 0


def test_status_null_data_is_blocked():
    _fetch_with([FakeRes(200, body={"data": None})] * 3)
    assert P._LAST_FETCH_BLOCKED is True
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 3


def test_status_non_json_body_is_blocked_not_raised():
    """차단 페이지(HTML)는 json() 에서 터진다. 예전엔 예외가 그대로 올라가
    run 이 traceback 으로 죽었다 — 차단 종료 코드도 요약도 안 남았다."""
    ids = _fetch_with([FakeRes(200, raises=ValueError("Expecting value")) ] * 3)
    assert ids == []
    assert P._LAST_FETCH_BLOCKED is True
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 3


def test_status_rows_without_review_id_is_blocked():
    """리뷰처럼 생기지 않은 행만 왔다. 리뷰 응답이 아니다."""
    _fetch_with([FakeRes(200, [{"msg": "blocked"}])] * 3)
    assert P._LAST_FETCH_BLOCKED is True
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 3


def test_status_mixed_rows_keep_the_valid_ones():
    rows = [{"reviewId": 11}, {"noid": True}]
    ids = _fetch_with([FakeRes(200, rows)] * 3)
    assert ids == [11]
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 0
    assert P._LAST_FETCH_STATUS["cut_sorts"] == 0
    assert P._LAST_FETCH_STATUS["rows_seen"] == 3


def test_status_empty_page_in_the_middle_is_cut():
    """더 있다더니(hasNext=true) 다음 페이지가 비어서 왔다. 다 본 게 아니다."""
    ids = _fetch_with([FakeRes(200, [{"reviewId": 1}], has_next=True),
                       FakeRes(200, []),
                       FakeRes(200, ROWS),
                       FakeRes(200, ROWS)])
    assert P._LAST_FETCH_BLOCKED is False
    assert P._LAST_FETCH_STATUS["cut_sorts"] == 1
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 0
    assert sorted(ids) == [1, 2]


def test_status_cut_mid_pagination():
    """첫 페이지는 200, 다음 페이지에서 429. 차단으로는 안 세지만 받다 말았다."""
    _fetch_with([FakeRes(200, [{"reviewId": 1}], has_next=True), FakeRes(429),
                 FakeRes(200, ROWS), FakeRes(200, ROWS)])
    assert P._LAST_FETCH_BLOCKED is False
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 0
    assert P._LAST_FETCH_STATUS["cut_sorts"] == 1
    assert P._LAST_FETCH_STATUS["ok_sorts"] == 3


def test_status_no_new_but_rows_came():
    ids = _fetch_with([FakeRes(200, [{"reviewId": 7}])] * 3, existing={7})
    assert ids == []
    assert P._LAST_FETCH_STATUS["rows_seen"] == 3   # 행은 왔다
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 0


def test_status_empty_first_page_with_has_next_is_not_an_answer():
    """준 건 없는데 '다음이 더 있다'고 한다. 리뷰가 0개라면 더 있을 것도 없다.

    고치기 전에는 이 응답이 ok_sorts 로 세어져 '이 상품은 리뷰가 없다'가 됐고,
    competitor_pipeline 이 보유 0개 상품에 도장을 찍었다.
    """
    _fetch_with([FakeRes(200, [], has_next=True)] * 3)
    assert P._LAST_FETCH_BLOCKED is True
    assert P._LAST_FETCH_STATUS == {"sorts": 3, "ok_sorts": 0, "blocked_sorts": 3,
                                    "cut_sorts": 0, "rows_seen": 0}


def test_status_one_sort_empty_with_has_next_is_not_confirmed():
    """한 정렬만 그렇게 와도 '다 봤다'가 아니다 — 확정 판정에서 걸린다."""
    _fetch_with([FakeRes(200, [], has_next=True),
                 FakeRes(200, ROWS), FakeRes(200, ROWS)])
    assert P._LAST_FETCH_STATUS["ok_sorts"] == 2
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 1
    assert CP._fetch_was_confirmed(P._LAST_FETCH_STATUS) is False


def test_status_empty_with_has_next_mid_pagination_is_cut():
    """2페이지가 비어서 왔는데 또 '더 있다'고 한다. 받다 만 것으로 센다."""
    ids = _fetch_with([FakeRes(200, [{"reviewId": 1}], has_next=True),
                       FakeRes(200, [], has_next=True),
                       FakeRes(200, ROWS),
                       FakeRes(200, ROWS)])
    assert P._LAST_FETCH_BLOCKED is False
    assert P._LAST_FETCH_STATUS["cut_sorts"] == 1
    assert P._LAST_FETCH_STATUS["blocked_sorts"] == 0
    assert sorted(ids) == [1, 2]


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
