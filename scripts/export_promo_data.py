"""
올영픽 / 오특 raw 데이터 CSV 추출
- 올영픽: exports/olivepick_YYYYMMDD.csv  (월 컬럼 포함, 최신 수집일 기준)
- 오특:   exports/today_deal_YYYYMMDD.csv  (날짜 컬럼 포함, 전체 이력)
"""
import csv
import os
import sys
from datetime import date

sys.path.append(os.path.dirname(os.path.dirname(__file__)))
from db.schema import get_conn

OUTPUT_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "exports")
os.makedirs(OUTPUT_DIR, exist_ok=True)

TODAY = date.today().strftime("%Y%m%d")


def export_olivepick(conn):
    with conn.cursor() as cur:
        cur.execute("""
            SELECT
                TO_CHAR(collected_at, 'YYYY-MM') AS month,
                collected_at,
                rank_position,
                goods_no,
                goods_name,
                category_name,
                is_ours
            FROM promo_items
            WHERE promo_type = 'olivepick'
            ORDER BY collected_at DESC, rank_position ASC NULLS LAST
        """)
        rows = cur.fetchall()

    if not rows:
        print("올영픽 데이터 없음")
        return

    # 월별 최신 수집일만 추출
    latest_by_month: dict[str, str] = {}
    for r in rows:
        m = r['month']
        d = str(r['collected_at'])
        if m not in latest_by_month or d > latest_by_month[m]:
            latest_by_month[m] = d

    # 최신 수집일 행만 필터
    filtered = [r for r in rows if str(r['collected_at']) == latest_by_month[r['month']]]

    path = os.path.join(OUTPUT_DIR, f"olivepick_{TODAY}.csv")
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['월', '수집일', '순위', '상품번호', '상품명', '카테고리', '자사여부'])
        for r in filtered:
            writer.writerow([
                r['month'],
                r['collected_at'],
                r['rank_position'] if r['rank_position'] else '',
                r['goods_no'],
                r['goods_name'] or '',
                r['category_name'] or '',
                'Y' if r['is_ours'] else 'N',
            ])

    months = len(latest_by_month)
    print(f"올영픽 저장: {path}  ({months}개월, {len(filtered)}행)")


def export_today_deal(conn):
    with conn.cursor() as cur:
        cur.execute("""
            SELECT
                collected_at,
                rank_position,
                goods_no,
                goods_name,
                category_name,
                is_ours
            FROM promo_items
            WHERE promo_type = 'today_deal'
            ORDER BY collected_at DESC, rank_position ASC NULLS LAST
        """)
        rows = cur.fetchall()

    if not rows:
        print("오특 데이터 없음")
        return

    path = os.path.join(OUTPUT_DIR, f"today_deal_{TODAY}.csv")
    with open(path, 'w', encoding='utf-8-sig', newline='') as f:
        writer = csv.writer(f)
        writer.writerow(['날짜', '순위', '상품번호', '상품명', '카테고리', '자사여부'])
        for r in rows:
            writer.writerow([
                r['collected_at'],
                r['rank_position'] if r['rank_position'] else '',
                r['goods_no'],
                r['goods_name'] or '',
                r['category_name'] or '',
                'Y' if r['is_ours'] else 'N',
            ])

    dates = len(set(str(r['collected_at']) for r in rows))
    print(f"오특 저장: {path}  ({dates}일, {len(rows)}행)")


def main():
    conn = get_conn()
    try:
        export_olivepick(conn)
        export_today_deal(conn)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
