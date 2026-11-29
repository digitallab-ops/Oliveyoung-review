/**
 * 화면 렌더가 조용히 실패하는 걸 막기 위한 알림 경로.
 *
 * 왜 필요했나 (2026-11-29):
 *   홈 화면이 "리뷰 0 / 상품 0 / 평점 0" 으로 떴다가 새로고침하니 돌아왔다.
 *   DB 도 배포된 앱도 멀쩡했다(운영 MCP 로 get_stats 0.25초, 46,246건 확인).
 *   원인은 page.tsx 의 safe(fn, fallback) 였다 — 쿼리가 터져도 0 을 리턴하고
 *   렌더는 "성공" 으로 끝나서, 그 0 짜리 페이지가 정상 결과로 캐시에 박혔다.
 *   에러도 알림도 없었다.
 *
 *   범인이 어떤 쿼리였는지는 끝내 못 밝혔다. Vercel Hobby 플랜의 런타임 로그
 *   보관 기간이 1시간이라, 확인하러 갔을 땐 이미 사라진 뒤였다.
 *   그래서 Vercel 로그에 기대지 않고 우리 슬랙에 남긴다.
 */

/** 같은 실패가 쏟아질 때 슬랙을 도배하지 않도록 키별로 10분에 한 번만 보낸다. */
const COOLDOWN_MS = 10 * 60 * 1000

/**
 * 주의: 서버리스라 이 Map 은 인스턴스마다 따로 산다. 인스턴스가 여럿 뜨면
 * 같은 실패가 그 수만큼 올 수 있다. 완벽한 중복 제거가 아니라 도배 방지용이다.
 * 알림이 아예 안 오는 것보다 몇 번 더 오는 쪽이 낫다고 보고 이렇게 뒀다.
 */
const lastSent = new Map<string, number>()

export async function alertOnce(key: string, text: string): Promise<void> {
  const now = Date.now()
  const prev = lastSent.get(key) ?? 0
  if (now - prev < COOLDOWN_MS) return
  lastSent.set(key, now)

  const url = process.env.SLACK_WEBHOOK_URL
  if (!url) {
    // 웹훅이 없으면 조용히 넘어가지 않는다. 그게 이 파일을 만든 이유다.
    console.error(`[alert] SLACK_WEBHOOK_URL 미설정 — 알림 못 보냄: ${text}`)
    return
  }

  // 이미 실패한 렌더 위에서 도는 코드다. 알림 때문에 더 느려지면 안 된다.
  const ac = new AbortController()
  const timer = setTimeout(() => ac.abort(), 3000)
  try {
    await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
      signal: ac.signal,
    })
  } catch (e) {
    console.error(`[alert] 전송 실패: ${e instanceof Error ? e.message : String(e)}`)
  } finally {
    clearTimeout(timer)
  }
}

/** 예외를 사람이 읽을 수 있는 한 줄로. */
export function errLine(e: unknown): string {
  return e instanceof Error ? `${e.name}: ${e.message}` : String(e)
}
