import OpenAI from 'openai'
import { NextResponse } from 'next/server'

// 상세페이지 초안 생성기(public/detail)의 'AI 로 문구 뽑기'를 받는 자리.
//
// 저 페이지는 원래 아티팩트 런타임에서 claude.use('sample') 로 모델을 불렀다.
// 대시보드 iframe 안에는 그 런타임이 없어서 index.html 의 대역 코드가
// sample 에 null 을 돌려줬고, 그래서 AI 버튼이 통째로 숨어 있었다.
// 고객이 "텍스트로만 나온다" 고 한 이유 중 하나다. 이 라우트가 그 자리를 맡는다.
//
// 모델은 대시보드 챗(api/chat)과 같은 것을 쓴다. 웹 앱에 꽂힌 키가
// OPENAI_API_KEY 하나뿐이라, 다른 걸 쓰면 배포 환경에 키를 또 넣어야 한다.
//
// 인증: middleware.ts 가 /api/auth, /api/mcp, /api/revalidate 를 뺀 전부에
// 로그인을 건다. 이 경로는 예외가 아니므로 로그인한 사람만 통과한다.

export const maxDuration = 60
export const dynamic = 'force-dynamic'

const MODEL = 'gpt-5.4-mini'
const MAX_PROMPT = 24_000

let _client: OpenAI | null = null
function getClient() {
  if (!_client) _client = new OpenAI({ apiKey: process.env.OPENAI_API_KEY })
  return _client
}

// '모든 칸 문구 뽑기'는 한 번에 긴 요청이 나가고 1분쯤 걸린다.
// 로그인한 내부 사용자만 쓰지만 버튼을 연타하면 그만큼 토큰을 태운다.
const WINDOW_MS = 60_000
const MAX_PER_WINDOW = 12
const hits: number[] = []
function rateLimited() {
  const now = Date.now()
  while (hits.length && now - hits[0] > WINDOW_MS) hits.shift()
  if (hits.length >= MAX_PER_WINDOW) return true
  hits.push(now)
  return false
}

// app.js 의 ERRMSG 가 아는 코드로만 답한다. 모르는 코드는 거기서
// '만들지 못했어요' 로 떨어지므로 새 코드를 지어내도 손해는 없다.
function fail(code: string) {
  return NextResponse.json({ ok: false, code })
}

// 모델이 ```json 울타리나 앞뒤 설명을 붙여도 건진다.
// 생성기는 배열([...])과 객체({...}) 를 둘 다 받으므로 response_format 으로
// 객체를 강제할 수 없다. 그래서 파싱을 느슨하게 한다.
function parseLoose(text: string): unknown {
  const t = text.trim().replace(/^```(?:json)?\s*/i, '').replace(/\s*```$/, '').trim()
  try {
    return JSON.parse(t)
  } catch {
    // 아래에서 첫 JSON 값만 잘라 다시 시도한다.
  }
  const starts = [t.indexOf('['), t.indexOf('{')].filter((i) => i >= 0)
  if (!starts.length) return undefined
  const s = Math.min(...starts)
  const open = t[s]
  const close = open === '[' ? ']' : '}'
  let depth = 0
  let inStr = false
  let esc = false
  for (let i = s; i < t.length; i++) {
    const c = t[i]
    if (esc) { esc = false; continue }
    if (c === '\\') { esc = true; continue }
    if (c === '"') { inStr = !inStr; continue }
    if (inStr) continue
    if (c === open) depth++
    else if (c === close && --depth === 0) {
      try { return JSON.parse(t.slice(s, i + 1)) } catch { return undefined }
    }
  }
  return undefined
}

// 생성기가 'AI 를 쓸 수 있나'를 먼저 물어보는 자리.
// 여기서 ok 가 아니면 버튼을 숨긴 채로 둔다 — 눌러 봐야 실패할 버튼을
// 보여주느니 지금처럼 안 보이는 편이 낫다.
export async function GET() {
  if (!process.env.OPENAI_API_KEY) {
    return NextResponse.json({ ok: false, code: 'not_granted' }, { status: 503 })
  }
  return NextResponse.json({ ok: true, model: MODEL })
}

export async function POST(req: Request) {
  if (!process.env.OPENAI_API_KEY) return fail('not_granted')

  let prompt = ''
  try {
    const body = await req.json()
    prompt = typeof body?.prompt === 'string' ? body.prompt : ''
  } catch {
    return fail('invalid_json')
  }

  if (!prompt.trim()) return fail('invalid_json')
  if (prompt.length > MAX_PROMPT) return fail('prompt_too_large')
  if (rateLimited()) return fail('rate_limited')

  let text = ''
  try {
    const res = await getClient().chat.completions.create({
      model: MODEL,
      messages: [{ role: 'user', content: prompt }],
    })
    text = res.choices?.[0]?.message?.content ?? ''
  } catch (e) {
    const status = (e as { status?: number })?.status
    if (status === 429) return fail('rate_limited')
    if (status === 400) return fail('refused')
    // 키 만료·모델 변경 같은 건 로그를 봐야 안다. 조용히 삼키지 않는다.
    console.error('[detail-copy]', e)
    return fail('failed')
  }

  if (!text.trim()) return fail('refused')
  const data = parseLoose(text)
  if (data === undefined) return fail('invalid_json')
  return NextResponse.json({ ok: true, data })
}
