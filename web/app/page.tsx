import { getStats, getInsights, getScoreDist, getProductStats, getTimeSeries, getProductNegatives, getProductSummaries, getCompetitorSummaries, getInsightsHistory, getProductRankingsByMode, getMarketRankings, getNewProducts, getNegativeAlerts, getOurRankingTimeline, getPromoStatus, getProductKeywords, getProductTopicInsights, getCompetitorInsights, getUnitPriceComparison, getPriceChanges, getDiscountStatus } from '@/lib/db'
import { readMarketInsight, readReviewInsight, readDailyBrief } from '@/lib/ai'
import PlatformShell from '@/components/PlatformShell'
import FeatureGuide from '@/components/FeatureGuide'
import { alertOnce, errLine } from '@/lib/alert'

export const revalidate = 300
export const maxDuration = 60

/** 헤드라인 쿼리가 빌드 중에 터졌을 때만 쓰는 임시값. 런타임에서는 안 쓴다. */
const statsDefault = { total_reviews: 0, total_products: 0, avg_score: 0, five_star_pct: 0, repurchase_pct: 0, repurchase_count: 0, five_star_count: 0, last_updated: null, rank_last_updated: null, promo_last_updated: null }


async function safe<T>(fn: () => Promise<T>, fallback: T, label?: string): Promise<T> {
  try {
    return await fn()
  } catch (e) {
    // 폴백은 돌려주되 조용히 넘어가지는 않는다. 이걸 삼키는 바람에
    // 섹션이 비어 있을 때 '데이터가 없음' 과 '쿼리 실패' 를 구분할 수 없었다.
    const name = label || fn.name || 'anon'
    console.error(`[page:safe] ${name}: ${errLine(e)}`)
    // Vercel Hobby 는 런타임 로그를 1시간만 보관한다. 위 console.error 는
    // 하루 뒤에 보러 가면 이미 없다(2026-11-29 에 실제로 그랬다).
    // 그래서 우리 슬랙에도 남긴다.
    await alertOnce(`page:safe:${name}`,
      `:warning: [OY] 대시보드 섹션 조회 실패 — ${name}\n${errLine(e)}\n` +
      `이 섹션은 빈 상태로 그려진다. 데이터가 없는 게 아니라 못 읽은 것이다.`)
    return fallback
  }
}

/**
 * 헤드라인 숫자(총 리뷰 수·상품 수·평점·재구매율)는 폴백을 쓰지 않는다.
 *
 * 여길 safe() 로 감싸 두는 바람에 쿼리가 터져도 '0' 이 정상값처럼 렌더됐고,
 * 그 0 짜리 페이지가 캐시에 박혀서 한참을 서빙됐다(2026-11-29).
 * 이제는 던진다. 재생성이 실패로 끝나면 Next 는 직전의 정상 페이지를
 * 계속 내주므로, 0 이 화면에 뜰 일이 없다.
 */
async function criticalStats() {
  try {
    return await getStats()
  } catch (e) {
    console.error(`[page:critical] getStats: ${errLine(e)}`)
    await alertOnce('page:critical:getStats',
      `:rotating_light: [OY] 대시보드 헤드라인 조회 실패 — getStats\n${errLine(e)}`)

    // 빌드 중에는 던지지 않는다. 빌드 시점에 DB 가 잠깐 흔들렸다고
    // 배포 자체가 실패하면, 관계없는 수정까지 전부 막힌다.
    // 빌드가 내놓은 임시 페이지는 revalidate=300 이라 5분 안에 교체된다.
    if (process.env.NEXT_PHASE === 'phase-production-build') {
      console.error('[page:critical] 빌드 단계라 폴백으로 넘어간다 — 배포 후 5분 내 교체된다')
      return statsDefault
    }
    throw e
  }
}

function formatLastUpdated(ts: string | null): string {
  if (!ts) return '-'
  const d = new Date(ts)
  if (isNaN(d.getTime())) return '-'
  const now = Date.now()
  const diffMs = now - d.getTime()
  if (diffMs < 0) return '방금 전'
  const diffH = Math.floor(diffMs / 3600000)
  // KST = UTC + 9h
  const kstH = (d.getUTCHours() + 9) % 24
  const kstM = d.getUTCMinutes()
  const hhmm = `${String(kstH).padStart(2, '0')}:${String(kstM).padStart(2, '0')}`
  if (diffMs < 3600000) return '방금 전'
  if (diffH < 24) return `${diffH}시간 전 (${hhmm})`
  if (diffH < 48) return `어제 ${hhmm}`
  return `${Math.floor(diffH / 24)}일 전 (${hhmm})`
}

export default async function Page() {
  const insightsDefault = { positive_keywords: [], negative_keywords: [], total_reviews: 0, skin_dist: [], top_product: null }
  const rankingsDefault = { best: [], avg: [], weekly: [], lastCollected: {} }

  const [stats, insights, scoreDist, productStats, timeSeries, negativeData, summaries, competitorSummaries, insightsHistory, rankingsData, marketRankings, newProducts, negativeAlerts, todayTimeline, promoStatus, productKeywords, competitorInsights, unitPrices, priceChanges, discountStatus, productTopics] = await Promise.all([
    criticalStats(),
    safe(getInsights, insightsDefault),
    safe(getScoreDist, []),
    safe(getProductStats, []),
    safe(getTimeSeries, []),
    safe(getProductNegatives, []),
    safe(getProductSummaries, []),
    safe(getCompetitorSummaries, []),
    safe(getInsightsHistory, []),
    safe(getProductRankingsByMode, rankingsDefault),
    safe(getMarketRankings, []),
    safe(getNewProducts, []),
    safe(getNegativeAlerts, []),
    safe(getOurRankingTimeline, []),
    safe(getPromoStatus, []),
    safe(getProductKeywords, []),
    safe(getCompetitorInsights, []),
    safe(getUnitPriceComparison, []),
    safe(() => getPriceChanges(), [], 'getPriceChanges'),
    safe(() => getDiscountStatus(), {
      entries: [], ours_avg: null, rival_avg: null,
      ours_count: 0, rival_count: 0, since: null,
    }, 'getDiscountStatus'),
    // 혼자 Promise.all 밖에서 순차로 돌아 전체 렌더에 그대로 더해지고 있었다
    safe(getProductTopicInsights, []),
  ])


  // 렌더 경로에서는 AI 를 생성하지 않는다. 캐시만 읽는다.
  // 전에는 캐시가 비면 여기서 OpenAI 를 부르고 최대 20초를 기다렸다.
  // 배포 직후나 KST 날짜가 바뀐 뒤 첫 로드가 그만큼 느려지던 원인이다.
  // 캐시를 채우는 건 /api/revalidate 쪽이고, 수집기(rank_collector 매시,
  // pipeline, promo_collector)가 수집 직후 그걸 호출한다.
  const [marketInsight, reviewInsight, dailyBrief] = await Promise.all([
    readMarketInsight(),
    readReviewInsight(),
    readDailyBrief(),
  ])

  return (
    <div className="min-h-screen bg-background">
      {/* 헤더 */}
      <header className="sticky top-0 z-40 bg-background/90 backdrop-blur-sm border-b border-border-subtle">
        <div className="mx-auto max-w-[1600px] px-4 md:px-6 h-14 flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <span className="font-label text-xs tracking-[0.12em] uppercase text-text-primary font-medium">
              CellFusionC
            </span>
            <span className="text-border">·</span>
            <span className="text-xs text-text-tertiary hidden sm:block">
              리뷰 인사이트
            </span>
          </div>
          <div className="flex items-center gap-2">
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-400 animate-pulse shrink-0" />
            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-0">
              {([
                { label: '리뷰',   ts: stats.last_updated },
                { label: '랭킹',   ts: stats.rank_last_updated },
                { label: '프로모', ts: stats.promo_last_updated },
              ] as const).map(({ label, ts }) =>
                ts ? (
                  <span key={label} className="text-xs text-text-tertiary whitespace-nowrap">
                    {label} <span className="text-text-secondary">{formatLastUpdated(ts)}</span>
                  </span>
                ) : null
              )}
            </div>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-[1600px] px-4 md:px-6 py-10 md:py-16">
        <div className="flex gap-8">
          {/* 왼쪽 기능 안내 사이드바 — 1400px 이상에서만 표시 */}
          <aside className="hidden 2xl:block w-52 shrink-0">
            <FeatureGuide />
          </aside>

          <div className="flex-1 min-w-0">
        <PlatformShell
          stats={stats}
          insights={insights}
          timeSeries={timeSeries}
          negativeData={negativeData}
          scoreDist={scoreDist}
          productStats={productStats}
          summaries={summaries}
          competitorSummaries={competitorSummaries}
          insightsHistory={insightsHistory}
          rankingsByMode={{ best: rankingsData.best, avg: rankingsData.avg, weekly: rankingsData.weekly }}
          rankingsLastCollected={rankingsData.lastCollected}
          marketRankings={marketRankings}
          aiInsight={marketInsight}
          reviewInsight={reviewInsight}
          dailyBrief={dailyBrief}
          newProducts={newProducts}
          negativeAlerts={negativeAlerts}
          todayTimeline={todayTimeline}
          promoStatus={promoStatus}
          productKeywords={productKeywords}
          productTopics={productTopics}
          competitorInsights={competitorInsights}
          unitPrices={unitPrices}
          priceChanges={priceChanges}
          discountStatus={discountStatus}
        />

          {/* 푸터 */}
          <footer className="pt-4 pb-8 text-center space-y-1.5">
            <p className="font-label text-[10px] tracking-[0.15em] uppercase text-text-tertiary">
              CellFusionC Review Intelligence
            </p>
            <p className="text-2xs text-text-tertiary/50">
              올리브영 공식 브랜드관 실구매 리뷰 기준 · 매일 오전 6시 자동 수집
            </p>
          </footer>
          </div>
        </div>
      </main>
    </div>
  )
}
