import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from dotenv import load_dotenv; load_dotenv()
from db.schema import get_conn

conn = get_conn()
with conn.cursor() as cur:
    cur.execute("""
        SELECT TO_CHAR(collected_at, 'YYYY-MM') as month, promo_type, COUNT(*) as cnt
        FROM promo_items
        GROUP BY month, promo_type ORDER BY month DESC, promo_type
        LIMIT 24
    """)
    print("=== promo_items monthly ===")
    for r in cur.fetchall():
        print(r['month'], r['promo_type'], r['cnt'])

    cur.execute("SELECT MAX(collected_at) as mx FROM promo_items WHERE promo_type='olivepick'")
    r = cur.fetchone()
    print(f"\nolivepick latest: {r['mx']}")

    cur.execute("""
        SELECT insight_month, COUNT(*) as cnt FROM promo_monthly_insights
        GROUP BY insight_month ORDER BY insight_month DESC LIMIT 10
    """)
    print("\n=== promo_monthly_insights ===")
    for r in cur.fetchall():
        print(r['insight_month'], r['cnt'])
conn.close()
