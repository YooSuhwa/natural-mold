'use client'

export type SkillMetricBarRow = {
  readonly key: string
  readonly label: string
  readonly ratio: number
  readonly display: string
  readonly tone: 'primary' | 'baseline'
  readonly meta?: string | null
}

function clampRatio(value: number): number {
  if (!Number.isFinite(value)) return 0
  return Math.max(0, Math.min(1, value))
}

export function SkillMetricBarList({
  rows,
  testId,
}: {
  readonly rows: readonly SkillMetricBarRow[]
  readonly testId?: string
}) {
  return (
    <div className="@container space-y-2" data-testid={testId}>
      {rows.map((row) => {
        const widthPct = clampRatio(row.ratio) * 100
        return (
          <div
            key={row.key}
            className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 @sm:flex-nowrap"
            data-testid="skill-metric-bar"
          >
            <span
              className="min-w-0 flex-1 truncate text-xs text-foreground/80 @sm:w-32 @sm:flex-none"
              title={row.label}
            >
              {row.label}
            </span>
            <div className="relative order-last h-5 w-full overflow-hidden rounded-md bg-muted/40 @sm:order-none @sm:w-auto @sm:flex-1">
              <div
                className="moldy-usage-bar h-full rounded-md transition-[width]"
                data-usage-metric={row.tone === 'primary' ? 'tokens' : 'baseline'}
                style={{ width: `${widthPct}%` }}
              />
            </div>
            <span className="shrink-0 text-right font-mono text-xs tabular-nums text-foreground/90 @sm:w-24">
              {row.display}
            </span>
            {row.meta ? (
              <span className="max-w-20 shrink-0 truncate text-right text-xs text-muted-foreground @sm:w-20">
                {row.meta}
              </span>
            ) : null}
          </div>
        )
      })}
    </div>
  )
}
