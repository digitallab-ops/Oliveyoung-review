import os
import sys
import json
import random
import time
from dotenv import load_dotenv

load_dotenv()
sys.path.append(os.path.dirname(os.path.dirname(__file__)))

from openai import OpenAI
from db.schema import get_conn, init_db, get_all_products, get_competitor_products

client = OpenAI()  # reads OPENAI_API_KEY from env

PROMPT = """다음은 올리브영 '{name}' 제품의 실구매 리뷰 {n}개입니다.

{reviews}

아래 JSON 형식으로 분석해주세요. JSON만 출력하세요:
{{
  "pros": ["장점1 (구체적으로)", "장점2", "장점3"],
  "cons": ["단점1 (구체적으로)", "단점2", "단점3"],
  "customer_profile": "주요 구매 고객층 한 문장 (피부 타입, 고민, 사용 목적 중심으로)"
}}"""


def _sample_reviews(reviews: list[dict], max_total: int = 40, per_score: int = 8) -> list[dict]:
    by_score: dict[int, list] = {}
    for r in reviews:
        by_score.setdefault(r['score'], []).append(r)
    sampled = []
    for s in sorted(by_score, reverse=True):
        pool = by_score[s]
        sampled.extend(random.sample(pool, min(per_score, len(pool))))
    if len(sampled) > max_total:
        sampled = random.sample(sampled, max_total)
    return sampled


def summarize_product(goods_name: str, reviews: list[dict]) -> dict:
    sampled = _sample_reviews(reviews)
    review_text = '\n'.join(
        f"[{r['score']}★] {str(r['content'] or '').replace(chr(10), ' ')[:200]}"
        for r in sampled
    )
    msg = client.chat.completions.create(
        model="gpt-4o-mini",
        max_tokens=800,
        messages=[{"role": "user", "content": PROMPT.format(
            name=goods_name, n=len(sampled), reviews=review_text
        )}]
    )
    text = msg.choices[0].message.content.strip()
    if '```' in text:
        text = text.split('```')[1]
        if text.startswith('json'):
            text = text[4:]
    return json.loads(text.strip())


STALE_DAYS = 30   # 이보다 오래된 요약만 다시 만든다


def run(mode: str = "ours", force: bool = False, limit: int = 0, stale_days: int = STALE_DAYS):
    """
    mode: 'ours' (자사만), 'competitors' (경쟁사만), 'all' (전체)
    """
    label = {'ours': '자사', 'competitors': '경쟁사', 'all': '전체'}.get(mode, '자사')
    print(f"=== 상품 리뷰 AI 요약 시작 ({label}) ===\n")
    conn = get_conn()
    conn.autocommit = True
    try:
        init_db(conn=conn)
        if mode == "competitors":
            products = get_competitor_products(conn=conn)
        elif mode == "all":
            with conn.cursor() as cur:
                cur.execute("SELECT goods_no, goods_name FROM products ORDER BY goods_name")
                products = list(cur.fetchall())
        else:
            products = get_all_products(conn=conn)

        print(f"상품 {len(products)}개\n")
        done = 0                 # 이번 run 에서 실제로 만든 수
        skipped_by_limit = 0     # 한도에 걸려 미룬 수

        for i, product in enumerate(products):
            goods_no = product['goods_no']
            goods_name = product['goods_name']

            with conn.cursor() as cur:
                cur.execute(
                    "SELECT score, content FROM reviews "
                    "WHERE goods_no = %s AND content IS NOT NULL AND content != ''",
                    (goods_no,)
                )
                reviews = list(cur.fetchall())

            if len(reviews) < 10:
                print(f"  ({i+1}/{len(products)}) {goods_name[:30]} -리뷰 부족 ({len(reviews)}개) 스킵")
                continue

            # 요약이 '있기만 하면' 영원히 건너뛰고 있었다. 그래서 리뷰가 아무리
            # 쌓여도 요약은 처음 만든 그대로였다 — 2026-12-04 기준 product_summaries
            # 418건이 전부 2026-07-06 에 멈춰 있었고, 경쟁사 탭이 5개월 묵은 내용을
            # 보여주고 있었다. 돌려도 전부 스킵이라 스케줄을 걸어도 소용없었다.
            # 오래된 것만 다시 만든다.
            if not force:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT generated_at < NOW() - make_interval(days => %s) AS stale "
                        "FROM product_summaries WHERE goods_no = %s",
                        (stale_days, goods_no)
                    )
                    row = cur.fetchone()
                if row and not row['stale']:
                    print(f"  ({i+1}/{len(products)}) {goods_name[:30]} -{stale_days}일 안에 만듦, 스킵")
                    continue

            # 한 번에 부르는 모델 호출 수를 묶는다. 경쟁사만 372개라
            # 제한이 없으면 한 run 이 몇 백 번을 부른다.
            if limit and done >= limit:
                print(f"  ({i+1}/{len(products)}) {goods_name[:30]} -이번 run 한도({limit}) 도달, 다음 run 에서")
                skipped_by_limit += 1
                continue

            print(f"  ({i+1}/{len(products)}) {goods_name[:30]} -{len(reviews)}개 리뷰 요약 중...")
            try:
                summary = summarize_product(goods_name, reviews)
                with conn.cursor() as cur:
                    cur.execute(
                        """INSERT INTO product_summaries (goods_no, summary_json, generated_at)
                           VALUES (%s, %s, NOW())
                           ON CONFLICT (goods_no) DO UPDATE SET
                               summary_json = EXCLUDED.summary_json,
                               generated_at = NOW()""",
                        (goods_no, json.dumps(summary, ensure_ascii=False))
                    )
                done += 1
                print(f"    장점: {summary['pros'][0] if summary['pros'] else '-'}")
                print(f"    단점: {summary['cons'][0] if summary['cons'] else '-'}")
            except Exception as e:
                if 'rate_limit' in str(e).lower() or '429' in str(e):
                    print(f"    rate limit - 60초 대기 후 재시도...")
                    time.sleep(60)
                    try:
                        summary = summarize_product(goods_name, reviews)
                        with conn.cursor() as cur:
                            cur.execute(
                                """INSERT INTO product_summaries (goods_no, summary_json, generated_at)
                                   VALUES (%s, %s, NOW())
                                   ON CONFLICT (goods_no) DO UPDATE SET
                                       summary_json = EXCLUDED.summary_json,
                                       generated_at = NOW()""",
                                (goods_no, json.dumps(summary, ensure_ascii=False))
                            )
                        done += 1
                        print(f"    재시도 성공")
                    except Exception as e2:
                        print(f"    재시도 실패: {e2}")
                else:
                    print(f"    오류: {e}")

            time.sleep(30)

        print("\n=== 완료 ===")
        note = f" / 한도에 걸려 미룬 것 {skipped_by_limit}개" if skipped_by_limit else ""
        print(f"\n=== 완료 — {label} 요약 {done}개 생성{note} ===")
        return 0
    finally:
        conn.close()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["ours", "competitors", "all"], default="ours")
    parser.add_argument("--force", action="store_true", help="최근에 만든 것도 다시 만든다")
    parser.add_argument("--limit", type=int, default=0, help="이번 run 에서 만들 최대 개수 (0=제한 없음)")
    parser.add_argument("--stale-days", type=int, default=STALE_DAYS, help="며칠 지난 요약을 다시 만들지")
    args = parser.parse_args()
    sys.exit(run(mode=args.mode, force=args.force, limit=args.limit,
                 stale_days=args.stale_days) or 0)
