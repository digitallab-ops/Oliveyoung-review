import os
import json
import psycopg2
from psycopg2.extras import RealDictCursor
from dotenv import load_dotenv

load_dotenv()

DATABASE_URL = os.environ["DATABASE_URL"]

_STOPWORDS_SQL = """
    '이','가','을','를','은','는','에','의','도','로','이고','하고',
    '있어','없어','같아','같은','너무','진짜','정말','많이','조금',
    '이거','거예요','에요','아요','어요','네요','해요','했어','해서',
    '그리고','그냥','근데','하지만','그런데','때문에','사용','구매',
    '후기','리뷰','상품','제품','배송','올리브영','한번','처음',
    '계속','매일','항상','하루','저는','제가','저도','이런','그런',
    '좋아','좋고','좋은','좋은데','좋았','바르고','피부','크림',
    '세럼','앰플','토너','로션','에센스','미스트','수분','보습',
    '좋아요','같아요','있어요','없어요','있어서','없어서','없이',
    '이에요','인데요','거든요','이라서','이라고','이라는','이라도',
    '처럼','에서','에도','으로','와서','이라','이며','이나',
    '약간','이건','이게','이번','이미','그간','그게','그건',
    '아요','어요','아서','어서','와요','되요','되어','됩니다',
    '해줘','해요','해서','해도','하면','하며','하는','한다',
    '있고','없고','같고','하고','이고','이든','인지','인데',
    '정도','때문','경우','기간','이후','이전','그후','이상',
    '사실','부분','느낌','생각','정말로','너무나','조금씩',
    '셀퓨전씨','셀퓨전','올리브','느낌이','느낌은','느낌도',
    '것같','것도','것이','건지','건데','거라','거고','거야',
    '엄청','꾸준히','아주','살짝','일단','다시','원래','아직',
    '항상','그냥','정도로','따로','더욱','특히','오히려','확실히',
    '바로','같이','함께','다들','많은','적은','없는','있는',
    '완전','요즘','생각보다','그래도','그러나','하지만','그리고',
    '선크림','선스틱','선케어','패드','파운데이션','쿠션','아이크림',
    '젤크림','수분크림','클렌징','폼클렌징','마스크팩','스킨케어',
    '발림','흡수','촉촉','냄새','향기','용량','가성비','색감','발색','지속',
    '얼굴','목','눈가','입술','피부결',
    '완전히','진짜로','별로','무난',
    '올영','브랜드','제형','텍스처','텍처'
"""

_SUFFIX_FILTER_SQL = """
    word !~ '(아요|어요|이에요|해요|하고|이고|이라|에서|으로|에도|처럼|아서|어서|와서|이며|이나|이든|없이|인데|한다|됩니다|해서|하면|하며|습니다|가|이|을|를|은|는|에|의|도|로|와|고|며|면|서|든|른|지|라|요|기|데|게|다|ㄹ|할|수|서|적)$'
"""


def _set_kst(conn):
    """접속 세션의 타임존을 KST 로 맞춘다.

    왜 필요한가:
      서버(Supabase)의 기본 타임존은 UTC 다. 그런데 수집기는 KST 기준으로
      날짜를 쓴다(rank_date, promo_items.collected_at, brief_date ...).
      그래서 `= CURRENT_DATE` 비교가 KST 00~09 시 사이에 '어제'를 가리켰다.
      파수꾼의 "올영픽 오늘 0건" 거짓 경보와, 신제품·가격급락 감지가 한 번도
      작동하지 못한 원인이 이것이다.

    왜 options 가 아니라 SET 인가:
      Supabase 풀러는 options 의 search_path 는 받아주면서 timezone 은
      조용히 무시한다(에러도 없이 UTC 로 남는다). 접속 뒤 SET 은 적용되고
      세션 모드(5432)에서 유지된다.

    autocommit 을 잠깐 켜는 이유:
      SET 도 트랜잭션의 일부라, 나중에 rollback 되면 같이 되돌아간다.
      바로 확정시켜야 세션 내내 유지된다.

    명시적으로 쓴 `AT TIME ZONE 'Asia/Seoul'` 들은 영향을 받지 않는다.
    """
    prev = conn.autocommit
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SET TIME ZONE 'Asia/Seoul'")
    finally:
        conn.autocommit = prev
    return conn


def get_conn():
    # connect_timeout: 없으면 DB 가 반쯤 죽었을 때 무한 대기한다.
    return _set_kst(psycopg2.connect(
        DATABASE_URL, cursor_factory=RealDictCursor, connect_timeout=15,
        options="-c statement_timeout=0 -c search_path=oliveyoung"))


def init_db(conn=None):
    def _run(c):
        with c.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS products (
                    goods_no     TEXT PRIMARY KEY,
                    goods_name   TEXT,
                    rating       REAL,
                    review_count TEXT,
                    first_seen   DATE DEFAULT CURRENT_DATE,
                    last_seen    DATE DEFAULT CURRENT_DATE,
                    is_competitor BOOLEAN NOT NULL DEFAULT false
                )
            """)
            cur.execute("""
                ALTER TABLE products
                    ADD COLUMN IF NOT EXISTS is_competitor BOOLEAN NOT NULL DEFAULT false
            """)
            cur.execute("""
                ALTER TABLE products
                    ADD COLUMN IF NOT EXISTS price INTEGER,
                    ADD COLUMN IF NOT EXISTS volume TEXT,
                    ADD COLUMN IF NOT EXISTS bundle_info TEXT,
                    ADD COLUMN IF NOT EXISTS detail_fetched_at DATE,
                    ADD COLUMN IF NOT EXISTS ingredients_raw TEXT,
                    ADD COLUMN IF NOT EXISTS ingredients_fetched_at DATE,
                    -- 경쟁사 리뷰 수집이 '이 상품은 더 볼 게 없다'고 판정한 날.
                    -- 사이트에 리뷰가 목표치보다 적은 상품은 영원히 목표에 못 닿아
                    -- 매 run 마다 정렬 3개를 처음부터 다시 훑는다. 그걸 막는다.
                    -- 확정된 결과에만 찍는다(차단/오류 때는 안 찍는다).
                    ADD COLUMN IF NOT EXISTS reviews_fetched_at DATE
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS reviews (
                    review_id     BIGINT PRIMARY KEY,
                    goods_no      TEXT REFERENCES products(goods_no),
                    content       TEXT,
                    score         SMALLINT,
                    skin_type     TEXT,
                    skin_trouble  TEXT,
                    is_repurchase BOOLEAN,
                    created_at    TEXT,
                    collected_at  TIMESTAMP DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_reviews_goods_no ON reviews(goods_no)
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_reviews_created_at ON reviews(created_at)
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS product_summaries (
                    goods_no      TEXT PRIMARY KEY REFERENCES products(goods_no),
                    summary_json  TEXT NOT NULL,
                    generated_at  TIMESTAMP DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS insights_snapshots (
                    id                SERIAL PRIMARY KEY,
                    snapshot_at       TIMESTAMP DEFAULT NOW(),
                    total_reviews     INT,
                    new_reviews       INT,
                    avg_score         NUMERIC(4,2),
                    repurchase_pct    NUMERIC(5,2),
                    five_star_pct     NUMERIC(5,2),
                    positive_keywords JSONB,
                    negative_keywords JSONB
                )
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_snapshots_at ON insights_snapshots(snapshot_at DESC)
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS product_rankings (
                    id            SERIAL PRIMARY KEY,
                    rank_date     DATE NOT NULL DEFAULT CURRENT_DATE,
                    goods_no      TEXT NOT NULL REFERENCES products(goods_no),
                    category_name TEXT NOT NULL,
                    rank_position INTEGER NOT NULL
                )
            """)
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_rankings_unique
                    ON product_rankings(rank_date, goods_no, category_name)
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_rankings_date
                    ON product_rankings(rank_date DESC)
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS market_rankings (
                    id            SERIAL PRIMARY KEY,
                    rank_date     DATE NOT NULL DEFAULT CURRENT_DATE,
                    rank_hour     SMALLINT NOT NULL DEFAULT 6,
                    category_name TEXT NOT NULL,
                    rank_position INTEGER NOT NULL,
                    goods_no      TEXT NOT NULL,
                    goods_name    TEXT NOT NULL
                )
            """)
            cur.execute("""
                ALTER TABLE market_rankings ADD COLUMN IF NOT EXISTS rank_hour SMALLINT NOT NULL DEFAULT 6
            """)
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_market_rankings_unique
                    ON market_rankings(rank_date, rank_hour, category_name, rank_position)
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_market_rankings_date
                    ON market_rankings(rank_date DESC)
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_market_rankings_goods
                    ON market_rankings(goods_no, category_name)
            """)
            # 카테고리별 최신 스냅샷 조회용. 이 인덱스가 없으면 대시보드의
            # getMarketRankings가 240만 행을 Seq Scan + 디스크 정렬한다(7초).
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_market_rankings_cat_recent
                    ON market_rankings(category_name, rank_date DESC, rank_hour DESC)
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS market_insights (
                    id           SERIAL PRIMARY KEY,
                    insight_date DATE NOT NULL DEFAULT CURRENT_DATE,
                    slot         TEXT NOT NULL DEFAULT 'am',
                    insight_text TEXT NOT NULL,
                    generated_at TIMESTAMP DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_market_insights_date_slot
                    ON market_insights(insight_date, slot)
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS review_insights (
                    id           SERIAL PRIMARY KEY,
                    insight_date DATE NOT NULL DEFAULT CURRENT_DATE,
                    insight_text TEXT NOT NULL,
                    generated_at TIMESTAMP DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_review_insights_date
                    ON review_insights(insight_date)
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS daily_briefs (
                    id           SERIAL PRIMARY KEY,
                    brief_date   DATE NOT NULL DEFAULT CURRENT_DATE,
                    brief_text   TEXT NOT NULL,
                    generated_at TIMESTAMP DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS idx_daily_briefs_date
                    ON daily_briefs(brief_date)
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS promo_items (
                    id            SERIAL PRIMARY KEY,
                    promo_type    VARCHAR(20) NOT NULL,
                    collected_at  DATE NOT NULL DEFAULT CURRENT_DATE,
                    rank_position SMALLINT,
                    goods_no      VARCHAR(20) NOT NULL,
                    goods_name    VARCHAR(200),
                    is_ours       BOOLEAN NOT NULL DEFAULT false,
                    UNIQUE (promo_type, collected_at, goods_no)
                )
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_promo_items_date
                    ON promo_items(collected_at DESC)
            """)
            cur.execute("""
                ALTER TABLE promo_items
                    ADD COLUMN IF NOT EXISTS category_name VARCHAR(100)
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_promo_items_type_date
                    ON promo_items(promo_type, collected_at DESC)
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS promo_monthly_insights (
                    month         CHAR(7)   PRIMARY KEY,
                    concept_tags  TEXT[]    NOT NULL DEFAULT '{}',
                    summary       TEXT      NOT NULL DEFAULT '',
                    generated_at  TIMESTAMP DEFAULT NOW(),
                    updated_at    TIMESTAMP DEFAULT NOW()
                )
            """)
            cur.execute("""
                ALTER TABLE promo_monthly_insights
                    ADD COLUMN IF NOT EXISTS action_points TEXT[] NOT NULL DEFAULT '{}'
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS promo_monthly_insights_history (
                    id            SERIAL PRIMARY KEY,
                    month         CHAR(7) NOT NULL,
                    concept_tags  TEXT[]  NOT NULL DEFAULT '{}',
                    summary       TEXT    NOT NULL DEFAULT '',
                    action_points TEXT[]  NOT NULL DEFAULT '{}',
                    saved_at      TIMESTAMP DEFAULT NOW()
                )
            """)
            cur.execute("""
                ALTER TABLE promo_monthly_insights_history
                    ADD COLUMN IF NOT EXISTS action_points TEXT[] NOT NULL DEFAULT '{}'
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_promo_insights_history_month
                    ON promo_monthly_insights_history(month, saved_at DESC)
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS product_topic_insights (
                    id           SERIAL PRIMARY KEY,
                    goods_no     TEXT NOT NULL,
                    insight_date DATE NOT NULL DEFAULT CURRENT_DATE,
                    topics_json  TEXT NOT NULL,
                    generated_at TIMESTAMP DEFAULT NOW(),
                    UNIQUE (goods_no, insight_date)
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS price_history (
                    id            SERIAL PRIMARY KEY,
                    goods_no      TEXT NOT NULL,
                    price         INT NOT NULL,
                    recorded_date DATE NOT NULL DEFAULT CURRENT_DATE,
                    UNIQUE(goods_no, recorded_date)
                )
            """)
            # price 한 칸만 쌓다 보니 그 값이 정가인지 세일가인지 구분이 안 됐다.
            # 게다가 parse_price 가 price-before(정가)를 우선해서, 사실상 정가만
            # 쌓고 있었다 — 35% 세일 중인 상품도 정가로 기록돼 "변동 없음"으로 보였다.
            # 상세 페이지에 정가·판매가·할인율·단가가 다 있으니 같이 저장한다.
            for col, typ in (('sale_price', 'INT'), ('base_price', 'INT'),
                             ('discount_rate', 'INT'), ('unit_price', 'INT'),
                             ('unit_basis', 'TEXT')):
                cur.execute(f"ALTER TABLE price_history "
                            f"ADD COLUMN IF NOT EXISTS {col} {typ}")
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_price_history_goods
                    ON price_history(goods_no, recorded_date DESC)
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS brand_events (
                    id           SERIAL PRIMARY KEY,
                    event_date   DATE NOT NULL,
                    event_type   VARCHAR(50) NOT NULL,
                    brand_name   TEXT,
                    goods_no     TEXT,
                    category_name TEXT,
                    event_detail JSONB,
                    source       VARCHAR(20) NOT NULL DEFAULT 'auto',
                    detected_at  TIMESTAMP DEFAULT NOW()
                )
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_brand_events_date
                    ON brand_events(event_date DESC)
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_brand_events_brand
                    ON brand_events(brand_name, event_date DESC)
            """)
            # event_detector 의 _save_events 는 ON CONFLICT DO NOTHING 으로
            # 중복을 막는다고 적혀 있었지만, 걸 유니크 제약이 없어서 실제로는
            # 아무것도 걸러 내지 못했다. 같은 날 감지기가 두 번 돌면 그대로
            # 두 줄이 쌓였다(2026-09-29 의 117행이 그렇게 생겼다).
            #
            # 키에 category_name 이 들어가야 한다. 한 상품이 같은 날 '선케어'
            # 와 '더모 코스메틱' 양쪽에서 순위가 뛰는 건 서로 다른 사건이고,
            # 카테고리를 빼면 그런 1,827 건이 중복으로 몰려 지워진다.
            #
            # olivepick 입·이탈과 신제품·가격급락은 category_name 이 NULL 이다.
            # 기본 유니크 인덱스는 NULL 을 서로 다른 값으로 보기 때문에 그쪽은
            # 전혀 막히지 않는다. NULLS NOT DISTINCT 로 NULL 끼리도 같다고 본다.
            cur.execute("""
                CREATE UNIQUE INDEX IF NOT EXISTS brand_events_uniq
                    ON brand_events (event_date, event_type, goods_no, category_name)
                    NULLS NOT DISTINCT
            """)
            cur.execute("""
                ALTER TABLE reviews
                    ADD COLUMN IF NOT EXISTS has_photo BOOLEAN NOT NULL DEFAULT false
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS competitor_insights (
                    id               SERIAL PRIMARY KEY,
                    week_start       DATE NOT NULL,
                    category_name    TEXT NOT NULL,
                    goods_no         TEXT NOT NULL,
                    goods_name       TEXT NOT NULL,
                    brand_name       TEXT,
                    rank_position    INT,
                    review_count     INT NOT NULL DEFAULT 0,
                    avg_score        NUMERIC(3,2),
                    positive_keywords JSONB NOT NULL DEFAULT '[]',
                    negative_keywords JSONB NOT NULL DEFAULT '[]',
                    is_ours          BOOLEAN NOT NULL DEFAULT FALSE,
                    generated_at     TIMESTAMP DEFAULT NOW(),
                    UNIQUE(week_start, category_name, goods_no)
                )
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_competitor_insights_week
                    ON competitor_insights(week_start DESC)
            """)
            cur.execute("""
                CREATE INDEX IF NOT EXISTS idx_competitor_insights_cat
                    ON competitor_insights(category_name, week_start DESC)
            """)

    if conn is not None:
        _run(conn)
        conn.commit()
    else:
        with get_conn() as c:
            _run(c)
            c.commit()


def upsert_products(products: list[dict], conn=None):
    if not products:
        return

    def _run(c):
        with c.cursor() as cur:
            for p in products:
                cur.execute("""
                    INSERT INTO products (goods_no, goods_name, rating, review_count,
                                          first_seen, last_seen, is_competitor)
                    VALUES (%s, %s, %s, %s, CURRENT_DATE, CURRENT_DATE, false)
                    ON CONFLICT (goods_no) DO UPDATE SET
                        goods_name   = EXCLUDED.goods_name,
                        rating       = EXCLUDED.rating,
                        review_count = EXCLUDED.review_count,
                        last_seen    = CURRENT_DATE,
                        -- 브랜드관이 주는 목록은 정의상 자사 상품이다.
                        -- rank_collector 가 자사 신제품을 Top100 에서 먼저 보면
                        -- upsert_competitor_products 로 is_competitor=true 를 박는다.
                        -- 그쪽은 DO NOTHING 이라 기존 행을 안 건드리지만, 먼저 꽂히면
                        -- 여기서 되돌려 주지 않는 한 영영 경쟁사로 남는다.
                        -- 실제로 자사 6종이 그 상태였다(2026-12-01 확인). 브랜드관
                        -- 목록이 7개월간 403 이라 바로잡을 기회가 없었던 탓이다.
                        is_competitor = false
                """, (p["goods_no"], p["goods_name"], p["rating"], p["review_count"]))

    if conn is not None:
        _run(conn)
    else:
        with get_conn() as c:
            _run(c)
            c.commit()


def _strip_nul(s) -> str:
    """PostgreSQL은 NUL(0x00) 문자를 허용하지 않음."""
    if isinstance(s, str):
        return s.replace('\x00', '')
    return s


def insert_review(review: dict, goods_no: str, conn=None) -> bool:
    """리뷰 한 건 적재. 실제로 행이 들어갔으면 True, 중복으로 버려졌으면 False.

    reviews 에는 고유 인덱스가 둘이다.
        reviews_pkey       (review_id)
        reviews_unique_idx (goods_no, COALESCE(content,''), COALESCE(created_at,''))
    ON CONFLICT 에 타겟을 안 줬으므로 둘 다에 걸린다. 즉 review_id 가 새로워도
    같은 상품에 같은 날짜·같은 본문("좋아요" 류)이면 조용히 버려진다.
    호출부가 이걸 구분하지 못해 로그가 실제 적재량의 10배를 '저장'이라고 찍었다
    (2026-11-26 실측: 로그 '신규 251개 저장' vs 그 시각 DB 적재 26행).
    """
    profile = review.get("profileDto") or {}
    trouble = json.dumps(profile.get("skinTrouble", []), ensure_ascii=False)
    has_photo = bool(review.get("imageList")) or bool(review.get("photoReviewYn"))
    params = (
        review["reviewId"],
        goods_no,
        _strip_nul(review.get("content", "")),
        review.get("reviewScore"),
        _strip_nul(profile.get("skinType")),
        _strip_nul(trouble),
        review.get("isRepurchase", False),
        review.get("createdDateTime"),
        has_photo,
    )
    sql = """
        INSERT INTO reviews
            (review_id, goods_no, content, score, skin_type, skin_trouble, is_repurchase, created_at, has_photo)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT DO NOTHING
    """
    if conn is not None:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.rowcount > 0
    else:
        with get_conn() as c:
            with c.cursor() as cur:
                cur.execute(sql, params)
                inserted = cur.rowcount > 0
            c.commit()
            return inserted


def get_existing_review_ids(conn=None) -> set[int]:
    def _run(c):
        with c.cursor() as cur:
            cur.execute("SELECT review_id FROM reviews")
            return {r["review_id"] for r in cur.fetchall()}

    if conn is not None:
        return _run(conn)
    else:
        with get_conn() as c:
            return _run(c)


def get_all_products(conn=None) -> list[dict]:
    """자사 상품만 반환 (is_competitor=false)"""
    def _run(c):
        with c.cursor() as cur:
            cur.execute("SELECT goods_no, goods_name FROM products WHERE is_competitor = false ORDER BY goods_name")
            return list(cur.fetchall())

    if conn is not None:
        return _run(conn)
    else:
        with get_conn() as c:
            return _run(c)


def get_competitor_products(conn=None) -> list[dict]:
    def _run(c):
        with c.cursor() as cur:
            cur.execute("SELECT goods_no, goods_name FROM products WHERE is_competitor = true ORDER BY goods_name")
            return list(cur.fetchall())

    if conn is not None:
        return _run(conn)
    else:
        with get_conn() as c:
            return _run(c)


def upsert_competitor_products(products: list[dict], conn=None):
    """경쟁사 상품 등록 (기존 자사 상품은 건드리지 않음)"""
    if not products:
        return

    def _run(c):
        with c.cursor() as cur:
            for p in products:
                cur.execute("""
                    INSERT INTO products (goods_no, goods_name, is_competitor)
                    VALUES (%s, %s, true)
                    ON CONFLICT (goods_no) DO NOTHING
                """, (p["goods_no"], p["goods_name"]))

    if conn is not None:
        _run(conn)
    else:
        with get_conn() as c:
            _run(c)
            c.commit()


def snapshot_insights(new_reviews: int, conn=None):
    kw_sql = """
        SELECT word, COUNT(*) AS cnt FROM (
            SELECT UNNEST(REGEXP_MATCHES(content, '[가-힣]{{2,6}}', 'g')) AS word
            FROM reviews WHERE {score_filter} AND content IS NOT NULL AND content != ''
        ) t
        WHERE word NOT IN ({stopwords})
        AND {suffix}
        AND LENGTH(word) >= 2
        GROUP BY word ORDER BY cnt DESC LIMIT 10
    """.format(
        stopwords=_STOPWORDS_SQL,
        suffix=_SUFFIX_FILTER_SQL,
        score_filter="{score_filter}",
    )

    def _run(c):
        with c.cursor() as cur:
            cur.execute("""
                SELECT COUNT(*) AS total,
                       ROUND(AVG(score)::numeric, 2) AS avg_score,
                       ROUND(SUM(CASE WHEN is_repurchase THEN 1 ELSE 0 END)::numeric
                             / NULLIF(COUNT(*), 0) * 100, 1) AS repurchase_pct,
                       ROUND(SUM(CASE WHEN score = 5 THEN 1 ELSE 0 END)::numeric
                             / NULLIF(COUNT(*), 0) * 100, 1) AS five_star_pct
                FROM reviews
            """)
            stats = cur.fetchone()

            cur.execute(kw_sql.replace("{score_filter}", "score >= 4"))
            pos_kw = [{"word": r["word"], "cnt": r["cnt"]} for r in cur.fetchall()]

            cur.execute(kw_sql.replace("{score_filter}", "score <= 2"))
            neg_kw = [{"word": r["word"], "cnt": r["cnt"]} for r in cur.fetchall()]

            cur.execute("""
                INSERT INTO insights_snapshots
                    (total_reviews, new_reviews, avg_score, repurchase_pct, five_star_pct,
                     positive_keywords, negative_keywords)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (
                stats["total"], new_reviews,
                stats["avg_score"], stats["repurchase_pct"], stats["five_star_pct"],
                json.dumps(pos_kw, ensure_ascii=False),
                json.dumps(neg_kw, ensure_ascii=False),
            ))

    if conn is not None:
        _run(conn)
    else:
        with get_conn() as c:
            _run(c)
            c.commit()
