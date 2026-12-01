"""이벤트 목록 li — onclick/data 속성 상세"""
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

# li 71개 중 올영픽 있는 것 찾기 — 전체 속성 출력
lis = soup.find_all('li')
for i, li in enumerate(lis):
    txt = li.get_text(strip=True)
    img = li.find('img')
    alt = img.get('alt', '') if img else ''
    if '올영픽' in txt or 'PICK한 이 달' in alt or '올리브영이 PICK' in alt:
        print(f"\n=== li[{i}] 올영픽 발견 ===")
        print(str(li)[:2000])

# 전체 이벤트에서 dispCatNo가 있는 onclick 찾기
print("\n=== onclick에 dispCatNo 있는 요소 ===")
for tag in soup.find_all(True):
    onclick = tag.get('onclick', '')
    if 'dispCatNo' in onclick:
        print(f"  <{tag.name}> onclick={onclick[:200]}")

# data-link 또는 data-url 속성
print("\n=== data-link / data-url 속성 ===")
for tag in soup.find_all(True):
    for attr in ['data-link', 'data-url', 'data-href', 'data-evt-url', 'data-move']:
        if tag.get(attr):
            txt = tag.get_text(strip=True)[:30]
            print(f"  <{tag.name} {attr}={tag[attr][:100]!r}> {txt!r}")

# li들의 모든 속성
print("\n=== 이벤트 li 속성들 ===")
event_lis = [li for li in soup.find_all('li') if li.find('img') and li.find('a')]
for li in event_lis[18:24]:  # 올영픽 근처
    img = li.find('img')
    a = li.find('a')
    print(f"\nli attrs: {dict(li.attrs)}")
    if a: print(f"a attrs: {dict(a.attrs)}")
    if img: print(f"img attrs: {dict(img.attrs)}")
