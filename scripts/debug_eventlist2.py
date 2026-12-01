"""이벤트 목록 상세 구조 — li 전체 덤프"""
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
soup = BeautifulSoup(r.text, 'html.parser')

# li 71개 내용 샘플
lis = soup.select('li.event_item, li.evt_item, [class*="event"] li, li[class*="event"]')

if not lis:
    # fallback: id="Container" 이후 li들
    container = soup.find('div', id='Container') or soup.find('div', id='contents') or soup.body
    lis = container.find_all('li') if container else []

print(f"이벤트 li 수: {len(lis)}")
for i, li in enumerate(lis[:30]):
    # a href
    links = li.find_all('a', href=True)
    imgs = li.find_all('img')
    txt = li.get_text(strip=True)[:60]
    hrefs = [a['href'][:100] for a in links]
    alts = [img.get('alt','')[:40] for img in imgs]
    if hrefs or alts or txt:
        print(f"  [{i}] text={txt!r}")
        for h in hrefs[:3]:
            print(f"       href={h}")
        for a in alts[:2]:
            print(f"       alt={a!r}")

# 전체 href 중 getPlanShop 또는 PICK 관련
print("\n=== 전체 링크 중 이벤트/기획전 관련 ===")
all_links = soup.find_all('a', href=True)
for lnk in all_links:
    href = lnk.get('href', '')
    txt = lnk.get_text(strip=True)[:50]
    onclick = lnk.get('onclick', '')[:100]
    if any(k in href for k in ['getPlanShop', 'dispCatNo', 'getEvent', '/event', 'planshop']):
        print(f"  {txt!r} -> {href[:120]}")
    elif '올영픽' in txt or 'PICK' in txt or '셀퓨전씨' in txt:
        print(f"  [match] {txt!r} -> {href[:80]} onclick={onclick[:80]}")
