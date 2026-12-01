# -*- coding: utf-8 -*-
"""리뷰가 한 건도 없는 자사 상품을 뒤늦게 채운다.

왜 필요한가:
    브랜드관 상품 목록이 2026-05-07 부터 403 으로 막혀 7개월간 갱신되지
    않았다. 그동안 올리브영에 올라온 자사 신제품은 수집 대상에 들어온 적이
    없어서 리뷰가 0건이다. 목록 수집을 고쳐도(pipeline.py) 평소 run 은
    36분 제한 안에서 돌아야 해서, 신제품 전체 이력을 한 번에 긁을 여유가
    없다. 그 한 번을 여기서 따로 한다.

    평소 수집기와 같은 함수를 쓴다. 다른 길로 긁어서 형식이 어긋나면
    나중에 그게 더 큰 일이다.

쓰는 법:
    python -m scripts.backfill_missing_reviews --dry-run   # 대상만 보여준다
    python -m scripts.backfill_missing_reviews             # 실제로 긁는다
    python -m scripts.backfill_missing_reviews --goods A000001004246 ...

안전:
    - 자사 상품(is_competitor=false)만 건드린다.
    - reviews 에 INSERT 만 한다. 지우거나 고치지 않는다.
    - 올리브영이 막기 시작하면(연속 3개 상품 전멸) 거기서 접는다.
      남은 건 다시 돌리면 이어서 한다 — 이미 받은 리뷰는 건너뛴다.
"""
from __future__ import annotations

import argparse
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# 평소 수집기는 _common.ps1 이 PYTHONIOENCODING 을 깔아 주지만, 이건 손으로
# 돌리는 스크립트라 콘솔이 cp949/cp1252 면 첫 한글 print 에서 죽는다.
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding='utf-8')
    except (AttributeError, ValueError):
        pass

import collector.pipeline as P  # noqa: E402
from db.schema import (  # noqa: E402
    get_conn, insert_review, upsert_products,
)


def targets(conn, only: list[str] | None) -> list[dict]:
    """리뷰가 0건인 자사 상품. --goods 를 주면 그것만."""
    with conn.cursor() as cur:
        if only:
            cur.execute("""
                SELECT goods_no, goods_name FROM products
                WHERE is_competitor = false AND goods_no = ANY(%s)
                ORDER BY goods_name
            """, (only,))
        else:
            cur.execute("""
                SELECT p.goods_no, p.goods_name
                FROM products p
                LEFT JOIN reviews r ON r.goods_no = p.goods_no
                WHERE p.is_competitor = false
                GROUP BY p.goods_no, p.goods_name
                HAVING COUNT(r.review_id) = 0
                ORDER BY p.goods_name
            """)
        return list(cur.fetchall())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--dry-run', action='store_true',
                    help='리뷰 수집은 하지 않고 대상만 보여준다 (상품 목록 갱신은 한다)')
    ap.add_argument('--goods', nargs='*', help='이 상품번호만 처리한다')
    ap.add_argument('--skip-refresh', action='store_true',
                    help='브랜드관 목록 갱신을 건너뛴다 (이미 돌렸을 때)')
    args = ap.parse_args()

    conn = get_conn()
    conn.autocommit = True
    try:
        # 1) 목록부터 갱신한다. 안 그러면 신제품이 products 에 없어서
        #    '리뷰 0건인 상품' 으로도 안 잡힌다.
        if not args.skip_refresh:
            print('[1/3] 브랜드관 상품 목록 갱신')
            try:
                ps = P.fetch_brand_products_requests(P.BRAND_CODE)
                upsert_products(ps, conn=conn)
                print(f'  → {len(ps)}개 업서트\n')
            except P.BrandFeedBlocked as e:
                print(f'  [중단] 목록을 못 받았다: {e}')
                print('  이걸 못 받으면 신제품이 products 에 없어서 백필할 대상도 못 찾는다.')
                return 1

        todo = targets(conn, args.goods)
        print(f'[2/3] 리뷰 0건인 자사 상품 {len(todo)}개')
        for p in todo:
            print(f'  {p["goods_no"]}  {(p["goods_name"] or "")[:52]}')
        if not todo:
            print('  채울 게 없다.')
            return 0
        if args.dry_run:
            print('\n--dry-run 이라 여기서 멈춘다.')
            return 0

        print(f'\n[3/3] 수집 시작 — 시간 제한 없음. 중간에 끊겨도 다시 돌리면 이어서 한다.\n')
        existing = P.get_existing_review_ids(conn=conn)
        total_new = total_dup = 0
        blocked_streak = 0

        for i, p in enumerate(todo, 1):
            goods_no = p['goods_no']
            name = (p['goods_name'] or goods_no)[:34]
            ids = P.fetch_new_review_ids(goods_no, existing)

            if P._LAST_FETCH_BLOCKED:
                blocked_streak += 1
                if blocked_streak >= P.MAX_BLOCKED_STREAK:
                    print(f'\n  [중단] 연속 {blocked_streak}개 상품이 전부 429/무응답 — '
                          f'올리브영이 막고 있다. {i}/{len(todo)} 에서 접는다.')
                    print('  잠시 뒤 같은 명령을 다시 돌리면 남은 것부터 이어서 한다.')
                    return 7
                print(f'  ({i}/{len(todo)}) {name} — 막힘 {blocked_streak}회')
                continue
            blocked_streak = 0

            if not ids:
                print(f'  ({i}/{len(todo)}) {name} — 리뷰 없음')
                continue

            print(f'  ({i}/{len(todo)}) {name} — {len(ids)}건 수집 중...', flush=True)
            got = dup = 0
            for rid in ids:
                detail = P.fetch_review_detail(rid)
                if detail:
                    if insert_review(detail, goods_no, conn=conn):
                        got += 1
                    else:
                        dup += 1
                    existing.add(rid)
                time.sleep(random.uniform(0.5, 1.0))
            total_new += got
            total_dup += dup
            print(f'       → 저장 {got}건' + (f' (중복 {dup})' if dup else ''))
            time.sleep(random.uniform(1.5, 2.5))

        dup_note = f' (내용 중복 {total_dup}개 제외)' if total_dup else ''
        print(f'\n완료 — 신규 {total_new}건 저장{dup_note}')
        return 0
    finally:
        conn.close()


if __name__ == '__main__':
    sys.exit(main() or 0)
