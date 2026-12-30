"""coupang_rank 의 자사 product_id 로드 검증.

전부 가짜(mock)로 돈다. 쿠팡도 DB 도 건드리지 않는다.
  - DATABASE_URL 은 닿을 수 없는 주소로 덮어쓴다(db.coupang_schema 가 import 시 읽는다)
  - undetected_chromedriver / winreg 는 가짜 모듈로 바꾼다 — 브라우저도, 레지스트리도 안 본다
  - get_conn / init_db / _init_driver / fetch_* / save_price_snapshots 도 가짜다
  - time / random 은 가짜라 sleep 이 시간을 '건너뛴다'

무엇을 지키는 테스트인가:
  2026-12 한 달(95 run) 내내 '자사 등록 상품 0개 로드'만 찍혔다. 쿠팡 쪽
  products 에는 is_ours 컬럼이 없는데 그 컬럼을 조회했고, except 가 예외를
  통째로 삼켰기 때문이다. 그래서 (1) 조회 대상이 실제로 값이 있는 순위
  테이블인지, (2) 실패를 삼키지 않고 로그로 남기는지를 못 박는다.

실행: python -m tests.test_coupang_rank_our_ids   (pytest 로도 돈다)
"""
import io
import os
import sys
import types
from contextlib import redirect_stdout

# db.coupang_schema 는 import 되는 순간 os.environ["DATABASE_URL"] 을 읽는다.
# 아래 값은 접속에 쓰이지 않는다(get_conn 을 통째로 갈아끼운다). 혹시라도
# 누가 실수로 접속을 시도해도 운영 DB 에 닿지 못하게 일부러 덮어쓴다.
os.environ["DATABASE_URL"] = "postgresql://offline:offline@127.0.0.1:1/offline_test"

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _install_stub_modules():
    """브라우저·레지스트리 의존을 걷어낸다 (리눅스에서도 돌게).

    coupang_rank 는 `-> uc.Chrome` 을 함수 정의 시점에 평가하므로 Chrome 속성이
    있어야 한다. winreg 는 윈도우에만 있는 표준 모듈이다.
    """
    if "undetected_chromedriver" not in sys.modules:
        uc = types.ModuleType("undetected_chromedriver")
        uc.Chrome = type("Chrome", (), {})
        uc.ChromeOptions = type("ChromeOptions", (), {})
        sys.modules["undetected_chromedriver"] = uc
    if "winreg" not in sys.modules:
        wr = types.ModuleType("winreg")
        wr.HKEY_CURRENT_USER = wr.HKEY_LOCAL_MACHINE = 0
        wr.OpenKey = wr.QueryValueEx = lambda *a, **kw: None
        sys.modules["winreg"] = wr


_install_stub_modules()

from collector import coupang_rank as CR  # noqa: E402


# ---------------------------------------------------------------- 가짜 부품

OUR_NAME = "셀퓨전씨 레이저 썬스크린 100"
RIVAL_NAME = "라운드랩 자작나무 선크림"


class FakeCursor:
    """RealDictCursor 흉내 — fetchall 이 dict 를 돌려준다."""

    def __init__(self, conn):
        self.conn = conn
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))
        if self.conn.raise_on_select:
            raise self.conn.raise_on_select
        # is_ours = TRUE 인 순위 행만 돌아온다고 보면 된다. 그 행이 '왜'
        # TRUE 인지(이름이냐 ID 냐)는 DB 에 남지 않는다 — 그래서 상품명을
        # 같이 받아야 한다.
        self._rows = [{"product_id": pid, "product_name": name}
                      for pid, name in self.conn.rows]

    def fetchall(self):
        return self._rows

    def close(self):
        pass


class FakeConn:
    def __init__(self, rows=(), raise_on_select=None):
        # rows: [(product_id, product_name), ...] — is_ours 로 저장돼 있는 순위 행
        self.rows = [tuple(r) for r in rows]
        self.raise_on_select = raise_on_select
        self.executed = []
        self.autocommit = False
        self.closed = False

    def cursor(self, *a, **kw):
        return FakeCursor(self)

    def close(self):
        self.closed = True


class FakeClock:
    """sleep 을 건너뛰는 가짜 time/random."""

    def __init__(self):
        self.slept = 0.0

    def sleep(self, s):
        self.slept += s

    def uniform(self, a, b):
        return a


class UndefinedColumn(Exception):
    """psycopg2.errors.UndefinedColumn 자리를 대신한다."""


# ---------------------------------------------------------------- 도우미

def _run_offline(conn, **overrides):
    """run() 을 네트워크·DB·브라우저 없이 끝까지 돌리고 출력을 돌려준다."""
    saved = {}
    clock = FakeClock()
    patches = {
        "get_conn": lambda: conn,
        "init_db": lambda conn=None: None,
        "_init_driver": lambda: object(),
        "_quit_driver": lambda d: None,
        "fetch_search_ranking": lambda d, kw: [],
        "fetch_category_ranking": lambda d, name, cid: [],
        "save_price_snapshots": lambda c, snaps: len(snaps),
        "revalidate_vercel": lambda: None,
        "time": clock,
        "random": clock,
    }
    patches.update(overrides)

    for name, value in patches.items():
        saved[name] = getattr(CR, name)
        setattr(CR, name, value)

    # run() 은 수집물이 0건이면 sys.exit(7) 한다. 이 테스트의 관심사가 아니라
    # 스냅샷이 한 건 있는 상태로 만들어 둔다.
    saved_snapshots = dict(CR._snapshots)
    saved_ids = set(CR._our_product_ids)
    CR._snapshots.clear()
    CR._snapshots["111"] = {"product_id": "111", "price": 1000}

    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            CR.run()
    finally:
        for name, value in saved.items():
            setattr(CR, name, value)
        CR._snapshots.clear()
        CR._snapshots.update(saved_snapshots)
        CR._our_product_ids = saved_ids
    return buf.getvalue()


# ---------------------------------------------------------------- 테스트

def test_조회_대상이_순위_테이블이다():
    """없는 컬럼(products.is_ours) 대신 실제로 값이 있는 테이블을 읽는다."""
    conn = FakeConn(rows=[("1", OUR_NAME), ("2", OUR_NAME)])
    CR._load_our_product_ids(conn)

    sql, params = conn.executed[0]
    assert "search_rankings" in sql
    assert "category_rankings" in sql
    # 쿠팡 products 에는 is_ours 컬럼이 없다. 다시 생기면 안 된다.
    assert "FROM products" not in sql
    # 상품명을 같이 받아야 '왜 TRUE 인지'를 되짚을 수 있다.
    assert "product_name" in sql
    assert params == (CR.OUR_ID_LOOKBACK_DAYS, CR.OUR_ID_LOOKBACK_DAYS)


def test_두_테이블의_합집합을_돌려준다():
    conn = FakeConn(rows=[("1", OUR_NAME), ("2", OUR_NAME),
                          ("2", OUR_NAME), ("3", OUR_NAME)])
    assert CR._load_our_product_ids(conn) == {"1", "2", "3"}


def test_조회가_비면_빈_집합():
    conn = FakeConn(rows=[])
    assert CR._load_our_product_ids(conn) == set()


def test_id_로_찍힌_자사표시가_다음_판정의_근거가_되지_않는다():
    """오탐이 스스로 갱신되던 순환을 재현한다 (2026-12-30 PR #8 검증 지적).

    예전 동작:
      1세대  ID 5 가 자사 이름으로 한 번 잡힌다            → 집합에 들어온다
      2세대  같은 자리에 타사 상품이 올라온다               → 이름은 타사인데
             ID 가 집합에 있으니 is_ours=TRUE 로 저장된다
      3세대  그 TRUE 행이 다시 30일 조회에 잡힌다           → 집합에 계속 남는다
      → 2~3세대가 서로를 먹여 살려 창이 있어도 영영 안 빠지고,
        coupang_pipeline 이 그 타사 상품의 리뷰까지 자사로 긁어 간다.
    """
    saved = set(CR._our_product_ids)
    try:
        # 1세대 — 이름으로 제대로 잡혔다
        CR._our_product_ids = CR._load_our_product_ids(
            FakeConn(rows=[("5", OUR_NAME)]))
        assert CR._our_product_ids == {"5"}

        # 2세대 — 같은 ID 가 타사 이름으로 바뀌었다.
        # 고치기 전에는 ID 때문에 True 였다. 이름이 있으면 ID 가 못 뒤집는다.
        assert CR._is_ours("5", RIVAL_NAME) is False
        # 이름이 아예 안 잡힌 줄은 여전히 구제한다 — 이게 이 집합의 유일한 쓸모다
        assert CR._is_ours("5", "") is True

        # 3세대 — 2세대가 저장했을 법한 행(타사 이름 + is_ours=TRUE)이
        # 다시 조회돼도 집합을 연장하지 못한다.
        assert CR._load_our_product_ids(
            FakeConn(rows=[("5", RIVAL_NAME)])) == set()

        # 이름이 빈 채로 저장된 행도 마찬가지다. ID 로 찍은 TRUE 가
        # 자기 자신을 근거로 되살아나면 안 된다.
        assert CR._load_our_product_ids(FakeConn(rows=[("5", "")])) == set()
        assert CR._load_our_product_ids(FakeConn(rows=[("5", None)])) == set()
    finally:
        CR._our_product_ids = saved


def test_조회_실패를_삼키지_않는다():
    """예전 코드는 except 로 통째로 삼켜 한 달을 놓쳤다."""
    conn = FakeConn(raise_on_select=UndefinedColumn('column "is_ours" does not exist'))
    try:
        CR._load_our_product_ids(conn)
    except UndefinedColumn:
        pass
    else:
        raise AssertionError("예외를 그대로 올려야 한다")


def test_run_이_실패를_로그로_남기고_계속_간다():
    conn = FakeConn(raise_on_select=UndefinedColumn('column "is_ours" does not exist'))
    out = _run_offline(conn)

    assert "[경고] 자사 product_id 로드 실패" in out
    assert "UndefinedColumn" in out
    assert 'column "is_ours" does not exist' in out
    assert "=== 완료 ===" in out   # 실패해도 수집은 이어간다
    assert "자사 product_id 0개 로드" not in out   # 성공한 척하지 않는다
    assert conn.closed


def test_run_이_불러온_개수를_찍는다():
    conn = FakeConn(rows=[("10", OUR_NAME), ("11", OUR_NAME), ("12", OUR_NAME)])
    out = _run_offline(conn)

    assert "자사 product_id 3개 로드" in out
    assert f"최근 {CR.OUR_ID_LOOKBACK_DAYS}일" in out
    assert "[경고]" not in out


def test_run_이_0개면_경고한다():
    """차단으로 순위가 비는 날과 구분이 돼야 한다."""
    conn = FakeConn(rows=[])
    out = _run_offline(conn)

    assert "자사 product_id 0개 로드" in out
    assert "[경고] 최근 순위 기록에 자사 상품이 한 건도 없다" in out


def test_이름이_비어야만_id_가_구제한다():
    """이 로드가 버는 것의 전부. 이름이 있으면 이름이 이긴다."""
    saved = set(CR._our_product_ids)
    try:
        CR._our_product_ids = set()
        assert CR._is_ours("7777", "") is False

        CR._our_product_ids = {"7777"}
        assert CR._is_ours("7777", "") is True
        assert CR._is_ours("7777", "   ") is True      # 공백뿐이어도 '비었다'
        assert CR._is_ours("7777", RIVAL_NAME) is False  # 이름이 있으면 이름이 이긴다

        # 이름만으로도 되던 판정은 그대로여야 한다
        assert CR._is_ours("8888", "셀퓨전씨 레이저 썬스크린") is True
        assert CR._is_ours("8888", "Cell Fusion C Toning Sunscreen") is True
        assert CR._is_ours("9999", RIVAL_NAME) is False
        assert CR._is_ours("9999", "") is False        # 모르는 ID 는 구제 안 된다
    finally:
        CR._our_product_ids = saved


# ---------------------------------------------------------------- 실행

if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items())
             if k.startswith("test_") and callable(v)]
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
        except Exception as e:
            failed += 1
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failed}/{len(tests)} 통과")
    sys.exit(1 if failed else 0)
