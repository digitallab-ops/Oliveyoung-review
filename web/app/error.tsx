'use client'

/**
 * 렌더가 터졌을 때 보여줄 화면.
 *
 * 이게 없으면 Next 기본 에러 화면이 뜬다. 그래서 page.tsx 가 핵심 쿼리 실패를
 * 삼키고 0 을 내보내고 있었다 — 터뜨리면 화면이 흉해지니까.
 * 이제 터뜨려도 되게 만든다. "0 이라고 거짓말하는 화면" 보다
 * "지금 못 읽었다고 말하는 화면" 이 낫다.
 */
export default function Error({
  error,
  reset,
}: {
  error: Error & { digest?: string }
  reset: () => void
}) {
  return (
    <div className="min-h-screen bg-background flex items-center justify-center px-6">
      <div className="max-w-md w-full text-center">
        <p className="font-label text-xs tracking-[0.12em] uppercase text-text-tertiary mb-4">
          CellFusionC · 리뷰 인사이트
        </p>
        <h1 className="text-lg font-medium text-text-primary mb-3">
          데이터를 불러오지 못했습니다
        </h1>
        <p className="text-sm text-text-secondary leading-relaxed mb-6">
          수집된 데이터는 그대로 있습니다. 화면을 만드는 중에 DB 조회가
          실패했습니다. 잠시 뒤 다시 시도해 주세요.
        </p>
        <button
          onClick={reset}
          className="px-4 py-2 text-sm rounded-md border border-border-subtle text-text-primary hover:bg-surface transition-colors"
        >
          다시 시도
        </button>
        {error.digest && (
          <p className="mt-6 text-xs text-text-tertiary font-mono break-all">
            오류 코드 {error.digest}
          </p>
        )}
      </div>
    </div>
  )
}
