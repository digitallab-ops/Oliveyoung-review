import sys, os, re
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
from dotenv import load_dotenv; load_dotenv()

try:
    from curl_cffi import requests as cf_requests
    sess = cf_requests.Session(impersonate='chrome124')
except ImportError:
    import requests as cf_requests
    sess = cf_requests.Session()

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/148.0.0.0 Safari/537.36',
    'Accept-Language': 'ko-KR,ko;q=0.9',
}
from bs4 import BeautifulSoup

# 1. 이벤트 목록에서 올영픽 항목 원본 보기
r = sess.get('https://www.oliveyoung.co.kr/store/main/getEventList.do', headers=HEADERS, timeout=20)
soup = BeautifulSoup(r.text, 'html.parser')

print("=== 올영픽 이벤트 원본 ===")
for li in soup.find_all('li'):
    evtNm_el = li.find('input', {'name': 'evtNm'})
    if not evtNm_el:
        continue
    nm = evtNm_el.get('value', '')
    if any(k in nm for k in ['올영PICK', '올영픽', 'OLIVEYOUNG PICK']):
        urlInfo_el = li.find('input', {'name': 'urlInfo'})
        url_val = urlInfo_el.get('value', '') if urlInfo_el else ''
        print(f"  evtNm: {nm}")
        print(f"  urlInfo: {url_val}")
        # dispCatNo 전체 추출
        m = re.search(r'dispCatNo=(\d+)', url_val)
        print(f"  dispCatNo 추출: {m.group(1) if m else 'NOT FOUND'}")
        print()

# 2. 현재 올영픽 페이지 직접 접근 테스트
import time
time.sleep(1)

# 탐색된 catno로 테스트
detected = '5000001000199'
print(f"=== getPlanShopDetail catno={detected} ===")
r2 = sess.get(
    'https://www.oliveyoung.co.kr/store/planshop/getPlanShopDetail.do',
    params={'dispCatNo': detected},
    headers=HEADERS, timeout=20
)
print(f"HTTP {r2.status_code}, 크기: {len(r2.text):,}자")
# prd_info 개수
cnt = len(BeautifulSoup(r2.text, 'html.parser').select('.prd_info'))
print(f".prd_info 개수: {cnt}")
# goodsNo 패턴
goods = re.findall(r'goodsNo=([A-Z0-9]+)', r2.text)
print(f"goodsNo 패턴 수: {len(set(goods))}")
if cnt == 0:
    # URL이 바뀐건지 확인
    print("\n페이지 title:")
    title = BeautifulSoup(r2.text, 'html.parser').find('title')
    print(f"  {title.get_text() if title else 'N/A'}")
    print("\n첫 500자:")
    print(r2.text[:500])
