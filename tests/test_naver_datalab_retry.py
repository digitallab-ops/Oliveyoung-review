"""naver_collector 의 DataLab 재시도와 오류 본문 기록 검증.

전부 가짜(mock)로 돈다. 네이버도 DB 도 OpenAI 도 건드리지 않는다.
  - DATABASE_URL / NAVER_CLIENT_ID / NAVER_CLIENT_SECRET 은 가짜 값으로 덮어쓴다
    (db.naver_schema 와 naver_collector 가 import 시 읽는다)
  - psycopg2 / openai 는 가짜 모듈로 바꾼다 — 드라이버가 깔려 있지 않아도 돈다
  - requests 는 가짜다. 실제 호출은 한 건도 나가지 않는다
  - time 도 가짜라 sleep 이 시간을 '건너뛴다'

무엇을 지키는 테스트인가:

  2026-12-30 21:00 수집이 DataLab 400 Bad Request 하나로 통째로 날아갔다.
  같은 날 09:00 실행은 45개를 받았고, 그날 밤 같은 payload 를 손으로 보냈을
  때도 200 이었다. startDate/endDate 와 키워드 그룹은 실행 시각과 무관하게
  같은 값이라(끝날짜가 datetime.today() 의 날짜 부분뿐이다) 세 요청이 완전히
  같았다 — 우리 payload 가 틀린 게 아니라 네이버 쪽 일시 오류였다.

  그런데 당시 코드는 (1) 재시도가 없어 한 번 튕기면 그 회차를 통째로 버렸고,
  (2) raise_for_status 의 메시지만 찍고 응답 본문을 버렸다. 그래서 로그에
  남은 건 '400 Bad Request' 한 줄뿐이라, 쿼터인지 payload 인지 저쪽 장애인지
  사후에 가릴 방법이 없었다.

  그래서 (1) 일시 오류면 재시도해서 살아 나오는지, (2) 끝내 실패해도 응답
  본문이 로그에 남는지, (3) 키가 로그로 새지 않는지, (4) 401/403 은 재시도
  없이 바로 포기하는지, (5) payload 가 실행 시각과 무관하게 같은지를 못 박는다.

실행: python -m tests.test_naver_datalab_retry   (pytest 로도 돈다)
"""
import io
import os
import sys
import types
from contextlib import redirect_stdout

# db.naver_schema 는 import 되는 순간 os.environ["DATABASE_URL"] 을,
# naver_collector 는 NAVER_CLIENT_ID/SECRET 을 읽는다. 아래 값은 어디에도
# 쓰이지 않는다(requests 를 통째로 갈아끼운다). 혹시라도 누가 실수로 접속을
# 시도해도 운영 DB·운영 키에 닿지 못하게 일부러 덮어쓴다.
os.environ["DATABASE_URL"] = "postgresql://offline:offline@127.0.0.1:1/offline_test"
os.environ.setdefault("NAVER_CLIENT_ID", "offline-test-id")
os.environ.setdefault("NAVER_CLIENT_SECRET", "offline-test-secret")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _install_stub_modules():
    """psycopg2 / openai 가 없어도 import 가 되게 가짜 모듈을 끼운다."""
    if "psycopg2" not in sys.modules:
        pg = types.ModuleType("psycopg2")

        def _no_connect(*a, **kw):
            raise AssertionError("테스트가 DB 에 접속하려 했다")

        pg.connect = _no_connect
        extras = types.ModuleType("psycopg2.extras")
        extras.RealDictCursor = object
        pg.extras = extras
        sys.modules["psycopg2"] = pg
        sys.modules["psycopg2.extras"] = extras

    if "openai" not in sys.modules:
        oa = types.ModuleType("openai")

        class _OpenAI:
            def __init__(self, *a, **kw):
                raise AssertionError("테스트가 OpenAI 를 부르려 했다")

        oa.OpenAI = _OpenAI
        sys.modules["openai"] = oa


_install_stub_modules()

import requests as _real_requests  # noqa: E402

from collector import naver_collector as NC  # noqa: E402


# ---------------------------------------------------------------- 가짜 부품

class FakeResponse:
    def __init__(self, status_code, body="", payload=None):
        self.status_code = status_code
        self.text = body
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


class FakePost:
    """requests.post 대역. 미리 정해 둔 응답을 차례로 돌려준다."""

    def __init__(self, *responses):
        self._queue = list(responses)
        self.calls = []

    def __call__(self, url, headers=None, json=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "json": json})
        if not self._queue:
            raise AssertionError("준비한 응답보다 많이 호출했다")
        nxt = self._queue.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


class FakeClock:
    """time 모듈 대역. 기다린 시간을 적어 두기만 하고 실제로는 안 잔다."""

    def __init__(self):
        self.slept = []

    def sleep(self, seconds):
        self.slept.append(seconds)


def _run_fetch(*responses):
    """fetch_trends 를 가짜 응답으로 돌리고 (결과, 출력, post, 시계) 를 돌려준다."""
    post = FakePost(*responses)
    clock = FakeClock()
    fake_requests = types.SimpleNamespace(
        post=post, exceptions=_real_requests.exceptions)

    real_requests, real_time = NC.requests, NC.time
    NC.requests, NC.time = fake_requests, clock
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            results = NC.fetch_trends(NC.TREND_KEYWORDS)
    finally:
        NC.requests, NC.time = real_requests, real_time
    return results, buf.getvalue(), post, clock


OK_BODY = {"results": [
    {"title": "선크림", "data": [{"period": "2026-12-28", "ratio": 42.0}]}]}


# ---------------------------------------------------------------- 검증

def test_일시_400_은_재시도해서_살아난다():
    """2026-12-30 21:00 에 난 바로 그 400. 다음 시도가 200 이면 회차를 안 버린다."""
    results, out, post, clock = _run_fetch(
        FakeResponse(400, '{"errorCode":"500","message":"Internal error"}'),
        FakeResponse(200, "{}", OK_BODY),
    )

    assert results == OK_BODY["results"], f"재시도로 받은 결과를 안 돌려줬다: {results}"
    assert len(post.calls) == 2, f"호출 횟수가 2가 아니다: {len(post.calls)}"
    assert clock.slept == [NC._RETRY_WAITS[0]], f"대기 시간이 다르다: {clock.slept}"
    assert "재시도" in out, f"재시도를 로그에 안 남겼다:\n{out}"
    print("  OK: 일시 400 은 재시도해서 살아난다")


def test_연결_오류와_5xx_도_재시도한다():
    """끊긴 연결도 같은 취급이다 — 마지막에 성공하면 성공이다."""
    results, out, post, clock = _run_fetch(
        _real_requests.exceptions.ConnectionError("connection reset"),
        FakeResponse(500, "upstream unavailable"),
        FakeResponse(200, "{}", OK_BODY),
    )

    assert results == OK_BODY["results"], f"결과가 비었다: {results}"
    assert len(post.calls) == 3, f"호출 횟수가 3이 아니다: {len(post.calls)}"
    assert clock.slept == list(NC._RETRY_WAITS), f"대기 시간이 다르다: {clock.slept}"
    print("  OK: 연결 오류와 5xx 도 재시도한다")


def test_끝까지_실패하면_응답_본문이_로그에_남는다():
    """'400 Bad Request' 한 줄로는 원인을 못 가린다. 본문이 있어야 한다."""
    body = '{"errorCode":"QUOTA_EXCEEDED","message":"Quota exceeded"}'
    results, out, post, clock = _run_fetch(
        FakeResponse(400, body), FakeResponse(400, body), FakeResponse(400, body),
    )

    attempts = len(NC._RETRY_WAITS) + 1
    assert results == [], f"실패인데 결과를 돌려줬다: {results}"
    assert len(post.calls) == attempts, f"호출이 {attempts}번이 아니다: {len(post.calls)}"
    assert "QUOTA_EXCEEDED" in out, f"응답 본문을 버렸다:\n{out}"
    assert "400" in out, f"상태 코드가 없다:\n{out}"
    print("  OK: 끝까지 실패해도 응답 본문이 로그에 남는다")


def test_키는_로그로_새지_않는다():
    """저쪽이 본문에 키를 되비쳐도 로그에 남기지 않는다."""
    leaky = "invalid key: %s / %s" % (NC.NAVER_ID, NC.NAVER_SECRET)
    results, out, post, clock = _run_fetch(
        FakeResponse(400, leaky), FakeResponse(400, leaky), FakeResponse(400, leaky),
    )

    assert results == []
    assert NC.NAVER_ID not in out, f"클라이언트 ID 가 로그에 남았다:\n{out}"
    assert NC.NAVER_SECRET not in out, f"시크릿이 로그에 남았다:\n{out}"
    assert "가려짐" in out, f"가린 흔적이 없다:\n{out}"
    print("  OK: 키는 로그로 새지 않는다")


def test_인증_오류는_재시도하지_않는다():
    """401/403 은 키 문제다. 기다려도 같은 답이 오니 쿼터만 축낸다."""
    for status in (401, 403):
        results, out, post, clock = _run_fetch(FakeResponse(status, "Unauthorized"))

        assert results == [], f"{status} 인데 결과를 돌려줬다: {results}"
        assert len(post.calls) == 1, f"{status} 를 재시도했다: {len(post.calls)}회"
        assert clock.slept == [], f"{status} 인데 기다렸다: {clock.slept}"
        assert "키를 확인" in out, f"{status} 안내가 없다:\n{out}"
    print("  OK: 401/403 은 재시도하지 않는다")


def test_payload_는_실행_시각과_무관하게_같다():
    """AM 과 PM 이 같은 요청을 보낸다는 전제를 못 박는다.

    이게 깨지면(예: 끝날짜에 시·분이 섞이면) '같은 요청인데 한쪽만 실패했다'는
    이번 진단 자체가 무너진다.
    """
    from datetime import datetime, timedelta

    _, _, post, _ = _run_fetch(FakeResponse(200, "{}", OK_BODY))
    sent = post.calls[0]["json"]

    today = datetime.today()
    assert sent["endDate"] == today.strftime("%Y-%m-%d"), sent["endDate"]
    expected_start = (today - timedelta(weeks=8)).strftime("%Y-%m-%d")
    assert sent["startDate"] == expected_start, sent["startDate"]
    assert len(sent["endDate"]) == 10, "끝날짜에 시각이 섞였다"
    assert len(sent["startDate"]) == 10, "시작날짜에 시각이 섞였다"
    assert sent["timeUnit"] == "week"
    # DataLab 은 키워드 그룹을 5개까지만 받는다.
    groups = len(sent["keywordGroups"])
    assert groups <= 5, f"그룹이 5개를 넘었다: {groups}"
    print(f"  OK: payload 는 실행 시각과 무관하게 같다 (그룹 {groups}개)")


def main():
    print("=== naver_collector DataLab 재시도 검증 ===")
    test_일시_400_은_재시도해서_살아난다()
    test_연결_오류와_5xx_도_재시도한다()
    test_끝까지_실패하면_응답_본문이_로그에_남는다()
    test_키는_로그로_새지_않는다()
    test_인증_오류는_재시도하지_않는다()
    test_payload_는_실행_시각과_무관하게_같다()
    print("=== 전부 통과 ===")


if __name__ == "__main__":
    main()
