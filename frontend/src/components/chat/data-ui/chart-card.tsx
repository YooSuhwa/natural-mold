'use client'

import { UsageChartEmpty, UsageChartFrame } from '@/components/usage/usage-chart-frame'
import { MoldyChartSvg } from '@/components/ui/chart-svg'

export interface ChartSeriesPoint {
  label: string
  value: number
}

export interface ChartCardProps {
  chartType: 'line' | 'bar'
  series: ChartSeriesPoint[]
  title?: string
  xLabel?: string
  yLabel?: string
}

export function ChartCard({ chartType, series, title, xLabel, yLabel }: ChartCardProps) {
  const resolvedTitle = title ?? ''

  if (series.length === 0) {
    return (
      <div className="my-2 max-w-xl" data-testid="data-ui-chart">
        <UsageChartFrame title={resolvedTitle} meta={yLabel ?? ''} testId="data-ui-chart-frame">
          <UsageChartEmpty testId="data-ui-chart-empty">—</UsageChartEmpty>
        </UsageChartFrame>
      </div>
    )
  }

  return (
    <div className="my-2 max-w-xl" data-testid="data-ui-chart" data-chart-type={chartType}>
      <UsageChartFrame title={resolvedTitle} meta={yLabel ?? ''} testId="data-ui-chart-frame">
        <div className="overflow-x-auto">
          <MoldyChartSvg
            ariaLabel={resolvedTitle}
            className="h-44 min-w-full text-primary"
            series={series}
            variant={chartType}
          />
        </div>
        {xLabel ? <p className="mt-1 text-center text-xs text-muted-foreground">{xLabel}</p> : null}
      </UsageChartFrame>
    </div>
  )
}
