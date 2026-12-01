"""이벤트 목록 페이지 구조 분석"""
import sys, re
sys.stdout.reconfigure(encoding='utf-8')
from curl_cffi import requests as cf_requests
from bs4 import BeautifulSoup

BASE_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36',
    'Accept-Language': 'ko-KR,ko;q=0.9',
    'Accept': 'text/html,application/xhtml+xml,*/*;q=0.9',
}
sess = cf_requests.Session(impersonate='chrome124')

r = sess.get('https://www.oliveyoung.co.kr/store/main/getEventList.do', headers=BASE_HEADERS, timeout=20)
print(f"status={r.status_code} len={len(r.text)}")
soup = BeautifulSoup(r.text, 'html.parser')
print(f"title={soup.title.string if soup.title else 'NONE'!r}")

# 올영픽 관련 링크
olivepick_links = [a for a in soup.find_all('a') if '올영픽' in a.get_text() or 'PICK' in a.get_text() or 'dispCatNo' in a.get('href','')]
print(f"\n올영픽/PICK 링크: {len(olivepick_links)}개")
for lnk in olivepick_links[:5]:
    print(f"  text={lnk.get_text(strip=True)[:50]!r} href={lnk.get('href','')[:120]}")

# 전체 이벤트 목록 구조
print(f"\n이벤트 목록 구조:")
event_items = soup.select('li.event_item, li.evt_item, .evt-list li, [class*="event"] li, li[class*="event"]')
print(f"  이벤트 li: {len(event_items)}개")

# 모든 planshop/dispCatNo 링크
planshop_links = [(a.get_text(strip=True)[:40], a.get('href','')[:120]) for a in soup.find_all('a') if 'dispCatNo' in a.get('href','') or 'getPlanShop' in a.get('href','')]
print(f"\ndispCatNo 링크 ({len(planshop_links)}개):")
for txt, href in planshop_links[:15]:
    print(f"  {txt!r} -> {href}")

# 셀퓨전씨 언급
cfc_ctx = re.findall(r'.{0,80}(셀퓨전씨|cellfusionc).{0,80}', r.text, re.IGNORECASE)
print(f"\n셀퓨전씨 언급: {len(cfc_ctx)}건")
for ctx in cfc_ctx[:5]:
    print(f"  {ctx[:160]}")

# 페이지 내 이미지 alt 텍스트 샘플
imgs = [(img.get('alt',''), img.get('src','')[:80]) for img in soup.find_all('img') if img.get('alt')]
print(f"\n이미지 alt ({len(imgs)}개) 샘플:")
for alt, src in imgs[:10]:
    print(f"  alt={alt[:50]!r} src={src}")
