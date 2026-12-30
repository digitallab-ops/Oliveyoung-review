"""coupang_rank 의 자사 판정 검증.

전부 가짜(mock)로 돈다. 쿠팡도 DB 도 건드리지 않는다.
  - DATABASE_URL 은 닿을 수 없는 주소로 덮어쓴다(db.coupang_schema 가 import 시 읽는다)
  - undetected_chromedriver / winreg 는 가짜 모듈로 바꾼다 — 브라우저도, 레지스트리도 안 본다
  - get_conn / init_db / _init_driver / fetch_* / save_price_snapshots 도 가짜다
  - time / random 은 가짜라 sleep 이 시간을 '건너뛴다'

무엇을 지키는 테스트인가:

  자사 판정은 상품명 문자열 하나로만 한다. 한때 DB 를 먼저 읽었는데
  (`SELECT product_id FROM products WHERE is_ours = TRUE`) 쿠팡 쪽 products
  에는 is_ours 컬럼이 없어 매 실행 죽었고 except 가 삼켜서 2026-12 한 달
  (96 run) 내내 '자사 등록 상품 0개 로드'만 찍혔다.

  고쳐서 되살리는 방향도 봤지만 접었다. 무엇을 읽어 오든 결국 상품명 매칭
  결과를 한 바퀴 돌려 다시 읽는 것이라 새로 아는 사실이 없고, 오히려 한 번
  들어온 오탐이 자기가 찍은 값을 근거로 매 실행 되살아난다.

  그래서 (1) 판정이 상품명만 보는지, (2) DB 를 다시 보지 않는지,
  (3) 과거 판정이 다음 판정에 섞여 들 여지가 없는지를 못 박는다.

실행: python -m tests.test_coupang_rank_is_ours   (pytest 로도 돈다)
"""
import inspect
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


OUR_NAME = "셀퓨전씨 레이저 썬스크린 100"
RIVAL_NAME = "라운드랩 자작나무 선크림"


# ---------------------------------------------------------------- 가짜 부품

class FakeCursor:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.conn.executed.append((sql, params))

    def fetchall(self):
        return []

    def close(self):
        pass


class FakeConn:
    def __init__(self):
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
    return buf.getvalue()


# ---------------------------------------------------------------- 테스트

def test_상품명으로만_자사를_판정한다():
    assert CR._is_ours(OUR_NAME) is True
    assert CR._is_ours("[1+1] 셀퓨전씨 토닝C 잡티 세럼") is True
    assert CR._is_ours("Cell Fusion C Toning Sunscreen") is True   # 띄어쓴 영문
    assert CR._is_ours("CELLFUSIONC Laser Sunscreen") is True      # 붙여 쓴 영문·대문자

    assert CR._is_ours(RIVAL_NAME) is False
    assert CR._is_ours("") is False
    assert CR._is_ours("   ") is False
    assert CR._is_ours(None) is False      # 이름 요소를 못 찾은 줄


def test_판정이_상품명만_받는다():
    """product_id 가 다시 끼어들 여지를 막는다.

    예전에는 (product_id, product_name) 을 받아 ID 가 이름을 이겼다. 쿠팡
    product_id 는 판매자가 같은 자리에 다른 상품을 올리면 재활용되므로,
    ID 로 판정하면 타사 상품이 자사로 남고 coupang_pipeline 이 그 타사
    리뷰까지 자사로 긁어 간다.
    """
    params = list(inspect.signature(CR._is_ours).parameters)
    assert params == ["product_name"], f"기대: ['product_name'], 실제: {params}"


def test_자사_판정에_db_조회가_남아_있지_않다():
    """없는 컬럼을 읽던 조회도, 그걸 고쳐 되살린 조회도 없어야 한다."""
    for gone in ("_load_our_product_ids", "_our_product_ids",
                 "_name_is_ours", "OUR_ID_LOOKBACK_DAYS"):
        assert not hasattr(CR, gone), f"{gone} 이 되살아났다"

    src = inspect.getsource(CR)
    # 주석으로 '한때 이랬다'고 설명하는 건 괜찮다. 코드로 남아 있으면 안 된다.
    code = "\n".join(l for l in src.splitlines() if not l.lstrip().startswith("#"))
    assert "is_ours = TRUE" not in code
    assert "WHERE is_ours" not in code


def test_과거_판정이_다음_판정에_섞이지_않는다():
    """오탐이 스스로 갱신되던 순환이 재발하지 않는다.

    예전 동작:
      1세대  ID 5 가 자사 이름으로 한 번 잡힌다       → 자사 ID 집합에 들어간다
      2세대  같은 자리에 타사 상품이 올라온다          → 이름은 타사인데 ID 때문에
             is_ours=TRUE 로 저장된다
      3세대  그 TRUE 행이 다시 조회돼 집합에 남는다    → 영영 안 빠진다

    판정이 상품명의 순수 함수면 1세대가 2세대에 영향을 줄 길이 없다.
    """
    assert CR._is_ours(OUR_NAME) is True        # 1세대
    assert CR._is_ours(RIVAL_NAME) is False     # 2세대 — 앞선 판정과 무관하다
    assert CR._is_ours(RIVAL_NAME) is False     # 3세대 — 몇 번을 불러도 같다
    assert CR._is_ours("") is False             # 이름이 비면 자사가 아니다
    assert CR._is_ours(OUR_NAME) is True        # 되돌아와도 같다


def test_run_이_시작할_때_아무것도_조회하지_않는다():
    """'자사 등록 상품 0개 로드' 처럼 거짓말하는 줄이 남지 않았는지까지 본다."""
    conn = FakeConn()
    out = _run_offline(conn)

    assert conn.executed == [], f"시작할 때 쿼리를 돌렸다: {conn.executed}"
    assert "자사 등록 상품" not in out
    assert "개 로드" not in out
    assert "=== 완료 ===" in out
    assert conn.closed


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
