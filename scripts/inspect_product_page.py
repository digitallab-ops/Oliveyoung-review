"""
랭킹 페이지 가격 파싱 테스트 (rate limit 해제 후 실행)
"""
import sys, re, os, time
sys.path.append(os.path.dirname(os.path.dirname(__file__)))
from collector.rank_collector import HEADERS, _IMPERSONATE, warm_session, _session_cookies, fetch_ranking
from curl_cffi import requests as cf_requests
from bs4 import BeautifulSoup

print("세션 워밍업...")
warm_session()

print("\n선케어 카테고리 Top 5 + 가격 파싱...")
try:
    results = fetch_ranking('900000100100001', '10000010011')
    for item in results[:5]:
        print(f"  {item['goods_no']}: {item['name'][:40]} → 가격: {item.get('price')}")

    prices_found = sum(1 for r in results if r.get('price'))
    print(f"\n가격 파싱 성공: {prices_found}/{len(results)}개")
except Exception as e:
    print(f"오류: {e}")
