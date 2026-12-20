import { useId } from 'react'
import { cn } from '@/lib/utils'

export interface MoldyChartPoint {
  readonly label: string
  readonly value: number
}

interface MoldyChartSvgProps {
  readonly ariaLabel: string
  readonly className?: string
  readonly series: readonly MoldyChartPoint[]
  readonly variant: 'bar' | 'line'
}

const CHART_PALETTE = [
  '#6366f1',
  '#10b981',
  '#f59e0b',
  '#ef4444',
  '#3b82f6',
  '#a855f7',
  '#ec4899',
  '#14b8a6',
] as const

const VIEW_H = 176
const PLOT_TOP = 21
const PLOT_BOTTOM = 137
const SIDE = 8

function seriesColor(index: number): string {
  return CHART_PALETTE[index % CHART_PALETTE.length]
}

function shortLabel(label: string) {
  const characters = Array.from(label)
  return characters.length <= 14 ? label : characters.slice(0, 13).join('') + '…'
}

export function MoldyChartSvg({ ariaLabel, className, series, variant }: MoldyChartSvgProps) {
  const descriptionId = useId()
  const labels = series.map(({ label }) => shortLabel(label))
  const step = series.reduce(
    (space, point, i) =>
      Math.max(space, Array.from(labels[i]).length * 12 + 16, String(point.value).length * 9 + 16),
    88,
  )
  const width = SIDE * 2 + step * series.length
  const values = series.map(({ value }) => value)
  const high = Math.max(0, ...values)
  const low = Math.min(0, ...values)
  const scale = Math.max(high, -low) || 1
  const span = high / scale - low / scale
  const y = (value: number) =>
    span
      ? PLOT_TOP + ((high / scale - value / scale) / span) * (PLOT_BOTTOM - PLOT_TOP)
      : PLOT_BOTTOM
  const zero = y(0)
  const x = (index: number) => SIDE + (index + 0.5) * step
  const barWidth = Math.min(step * 0.6, 64)

  return (
    <svg
      viewBox={`0 0 ${width} ${VIEW_H}`}
      width={width}
      height={VIEW_H}
      className={cn('moldy-chart-svg', className)}
      role="img"
      aria-label={ariaLabel}
      aria-describedby={descriptionId}
    >
      <desc id={descriptionId}>
        {series.map((point) => `${point.label} ${point.value}`).join(', ')}
      </desc>
      <line
        x1={SIDE}
        x2={width - SIDE}
        y1={zero}
        y2={zero}
        className="stroke-muted-foreground"
        strokeOpacity={0.6}
      />
      {variant === 'line' && (
        <polyline
          points={series.map((point, i) => `${x(i)},${y(point.value)}`).join(' ')}
          fill="none"
          stroke={seriesColor(0)}
          strokeWidth={2}
          strokeLinejoin="round"
          strokeLinecap="round"
        />
      )}
      {series.map((point, i) => {
        const top = y(point.value)
        return (
          <g key={`${point.label}-${i}`}>
            <title>
              {point.label} {point.value}
            </title>
            {variant === 'bar' ? (
              <rect
                x={x(i) - barWidth / 2}
                y={Math.min(top, zero)}
                width={barWidth}
                height={Math.abs(zero - top)}
                rx={2}
                fill={seriesColor(i)}
                opacity={0.9}
              />
            ) : (
              <circle cx={x(i)} cy={top} r={3} fill={seriesColor(i)} />
            )}
            <text
              x={x(i)}
              y={top + (point.value < 0 ? 14 : -8)}
              textAnchor="middle"
              className="fill-foreground tabular-nums"
              fontSize={12}
            >
              {point.value}
            </text>
            <text
              x={x(i)}
              y={VIEW_H - 6}
              textAnchor="middle"
              className="fill-muted-foreground"
              fontSize={12}
            >
              {labels[i]}
            </text>
          </g>
        )
      })}
    </svg>
  )
}
