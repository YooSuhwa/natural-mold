import { useLayoutEffect, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { TrendLine } from './trend-line'
import { ChevronLeftIcon, ChevronRightIcon } from 'lucide-react'
import { IconButton } from '@/components/shared/icon-button'
import { Button } from '@/components/ui/button'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { Input } from '@/components/ui/input'
import { chartPage, type Drill, type Summary, type Day, states, ms, percent, usd } from './model'
import { Choice, Panel, Stat } from './shared'
import styles from './trend.module.css'

type Open = (filter: Drill) => void

export function Indicators({ data }: { data: Summary }) {
  const t = useTranslations('dashboard.analytics')
  function delta(value: number | null, before: number | null, points = false) {
    if (value === null || before === null || !data.previous.started) return null
    const diff = value - before
    if (!diff) return t('unchanged')
    if (!points && !before) return t('new')
    const number = points ? diff * 100 : (diff * 100) / before
    return t('compare', {
      value:
        (number > 0 ? '+' : '') +
        (Math.abs(number) < 0.05 ? number.toPrecision(2) : number.toFixed(1)) +
        (points ? ' %p' : '%'),
    })
  }
  const prev = data.previous
  return (
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      <Stat label={t('started')} value={data.started} hint={delta(data.started, prev.started)} />
      <Stat
        label={t('failed')}
        value={data.outcomes.failed}
        hint={delta(data.outcomes.failed, prev.outcomes.failed)}
      />
      <Stat
        label={t('success')}
        value={percent(data.success.value)}
        hint={
          <>
            {data.success.denominator
              ? `${data.success.numerator} / ${data.success.denominator}`
              : t('noDenominator')}{' '}
            {delta(data.success.value, prev.success.value, true)}
          </>
        }
      />
      <Stat
        label={t('p95')}
        value={ms(data.latency_ms.p95)}
        hint={
          <>
            {delta(data.latency_ms.p95, prev.latency_ms.p95)}{' '}
            {t('samples', {
              count: data.latency_ms.sample_count,
              missing: data.latency_ms.missing_count,
            })}
          </>
        }
      />
    </div>
  )
}

export function Outcomes({ data, open }: { data: Summary; open?: Open }) {
  const t = useTranslations('dashboard.analytics')
  return (
    <Panel title={t('status')}>
      <div className="flex flex-wrap gap-2">
        {states.map((status) => {
          const label = `${t(status)} · ${data.outcomes[status]}`
          return open && data.outcomes[status] ? (
            <Button
              variant="outline"
              className="min-h-11"
              key={status}
              onClick={() => open({ status })}
            >
              {label}
            </Button>
          ) : (
            <span
              key={status}
              className="inline-flex min-h-11 items-center rounded-lg bg-muted px-3 text-caption"
            >
              {label}
            </span>
          )
        })}
      </div>
      <p className="text-caption text-muted-foreground">
        {t('formula')} · {t('awaiting', { count: data.pending_approval_within_interrupted })}
      </p>
    </Panel>
  )
}

export function Timing({ data }: { data: Summary }) {
  const t = useTranslations('dashboard.analytics')
  const latency = t('samples', {
    count: data.latency_ms.sample_count,
    missing: data.latency_ms.missing_count,
  })
  return (
    <Panel title={t('duration')}>
      <div className="grid gap-3 lg:grid-cols-3">
        <Stat label={t('p50')} value={ms(data.latency_ms.p50)} hint={latency} />
        <Stat label={t('p95')} value={ms(data.latency_ms.p95)} hint={latency} />
        <Stat
          label={t('first')}
          value={ms(data.ttft_ms.p50)}
          hint={t('samples', {
            count: data.ttft_ms.sample_count,
            missing: data.ttft_ms.missing_count,
          })}
        />
      </div>
      <p className="text-caption text-muted-foreground">{t('timing')}</p>
    </Panel>
  )
}

type Outcome = 'completed' | 'failed'
type Metric = 'status' | 'p50' | 'p95' | 'first' | 'billing'
const outcomes: Outcome[] = ['completed', 'failed']

export function Trends({
  data,
  open,
  costs,
  previousCosts,
}: {
  data: Summary
  open?: Open
  costs?: Record<string, string>
  previousCosts?: Record<string, string>
}) {
  const t = useTranslations('dashboard.analytics')
  const [choice, setChoice] = useState<Metric>(!data.started && costs ? 'billing' : 'status')
  const metric = choice === 'billing' && !costs ? 'status' : choice
  const [visible, setVisible] = useState(outcomes)
  const [start, setStart] = useState(0)
  const [end, setEnd] = useState(data.daily.length - 1)
  const [index, setIndex] = useState(end)
  const [drag, setDrag] = useState<number | null>(null)
  const [weekly, setWeekly] = useState(data.daily.length === 90)
  const days = data.daily.slice(start, end + 1)
  const selected = data.daily[index]
  const labels: Metric[] = ['status', 'p50', 'p95', 'first']
  if (costs) labels.push('billing')
  function value(row: Day, prior: boolean) {
    if (metric === 'billing') {
      const cost = (prior ? previousCosts : costs)?.[row.day]
      return cost == null ? null : Number(cost)
    }
    if (row.coverage === 'not_collected') return null
    if (metric === 'p95') return row.latency_ms.p95
    if (metric === 'p50') return row.latency_ms.p50
    return row.ttft_ms.p50
  }
  function range(a: number, b: number) {
    if (a < 0 || b < a) return
    setWeekly(false)
    setStart(a)
    setEnd(b)
    setIndex(b)
  }
  const grouped = weekly && metric === 'status'
  const chart = useRef<HTMLDivElement>(null)
  const [width, setWidth] = useState(0)
  useLayoutEffect(() => {
    const node = chart.current
    if (!node) return
    const measure = () => setWidth(node.clientWidth)
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(node)
    return () => observer.disconnect()
  }, [])
  const stride = grouped ? 7 : 1
  function readings(at: number, last: number, prior: boolean) {
    const source = prior ? data.previous_daily : data.daily
    if (metric !== 'status') return [value(source[at], prior)]
    const recorded = source.slice(at, last + 1).filter((day) => day.coverage !== 'not_collected')
    return visible.map((key) =>
      recorded.length ? recorded.reduce((sum, row) => sum + row.outcomes[key], 0) : null,
    )
  }
  function format(numbers: (number | null)[]) {
    return numbers
      .map((n, i) => {
        if (metric === 'billing') return n === null ? '—' : usd(String(n))
        if (metric !== 'status') return ms(n)
        return t(visible[i]) + ' ' + (n === null ? '—' : t('count', { count: n }))
      })
      .join(' · ')
  }
  const bars = days
    .filter((_, i) => i % stride === 0)
    .map((_, i) => {
      const at = start + i * stride
      const last = Math.min(at + stride - 1, end)
      return { at, last, numbers: readings(at, last, false) }
    })
  const values = bars.flatMap((b) => b.numbers).filter((n) => n !== null)
  const max = Math.max(0, ...values)
  const selectedBar = Math.floor((index - start) / stride)
  const active = bars[selectedBar]
  const { first, limit } = chartPage(bars.length, selectedBar, width)
  const page = bars.slice(first, limit)
  const prior = readings(active.at, active.last, true)
  const dateLabel = (rows: Day[]) =>
    rows[active.at].day + (grouped ? ' – ' + rows[active.last].day : '')
  return (
    <Panel title={t('trend')}>
      <div className="flex flex-wrap gap-2">
        <Choice
          label={t('trend')}
          value={metric}
          onChange={(key) => setChoice(labels.find((item) => item === key) ?? 'status')}
          items={labels.map((key) => [key, t(key)])}
        />
        {data.daily.length > 7 && (
          <>
            <Input
              type="date"
              className="min-h-11 w-auto max-w-full"
              aria-label={t('from')}
              min={data.daily[0].day}
              max={data.daily[end].day}
              value={data.daily[start].day}
              onChange={(e) =>
                range(
                  data.daily.findIndex((d) => d.day === e.target.value),
                  end,
                )
              }
            />
            <Input
              type="date"
              className="min-h-11 w-auto max-w-full"
              aria-label={t('to')}
              min={data.daily[start].day}
              max={data.daily.at(-1)?.day}
              value={data.daily[end].day}
              onChange={(e) =>
                range(
                  start,
                  data.daily.findIndex((d) => d.day === e.target.value),
                )
              }
            />
            <Button
              variant="outline"
              className="min-h-11"
              onClick={() => {
                range(0, data.daily.length - 1)
                setWeekly(data.daily.length === 90)
              }}
            >
              {t('restore')}
            </Button>
          </>
        )}
      </div>
      {metric === 'status' && (
        <div className="flex flex-wrap gap-2">
          {outcomes.map((key) => {
            const pressed = visible.includes(key)
            return (
              <Button
                key={key}
                variant={pressed ? 'secondary' : 'outline'}
                aria-pressed={pressed}
                className="min-h-11"
                disabled={pressed && visible.length === 1}
                onClick={() =>
                  setVisible(
                    outcomes.filter((item) => (item === key ? !pressed : visible.includes(item))),
                  )
                }
              >
                <span
                  className={
                    key === 'failed' ? 'text-status-danger-text' : 'text-primary-strong-text'
                  }
                >
                  {t(key)}
                </span>
              </Button>
            )
          })}
        </div>
      )}
      <div className="space-y-1 text-body tabular-nums">
        <p>
          {dateLabel(data.daily)} · <strong>{format(active.numbers)}</strong>
        </p>
        <p className="text-caption text-muted-foreground">
          {dateLabel(data.previous_daily)} ·{' '}
          {prior.every((n) => n === null) ? t('noPrevious') : format(prior)}
        </p>
        <p className="text-caption text-muted-foreground">
          {metric === 'billing' ? t('linkedInfo') : t('previous')}
        </p>
      </div>
      {metric !== 'billing' &&
        data.collected_from &&
        data.daily.some((day) => day.coverage === 'not_collected') && (
          <p className="text-caption text-muted-foreground">
            {t('collectedFrom', { day: data.collected_from })}
          </p>
        )}
      {bars.some((b) => b.numbers.includes(null)) && (
        <p className="text-caption text-muted-foreground">{t('notCollected')}</p>
      )}
      {page.length !== bars.length && (
        <div className="flex flex-wrap items-center justify-between gap-1">
          <IconButton
            className="size-11"
            label={t('earlierDates')}
            disabled={first === 0}
            onClick={() => setIndex(bars[first - 1].at)}
          >
            <ChevronLeftIcon />
          </IconButton>
          <span className="text-caption tabular-nums">
            {data.daily[page[0].at].day.slice(5)} –{' '}
            {data.daily[page[page.length - 1].last].day.slice(5)}
          </span>
          <IconButton
            className="size-11"
            label={t('laterDates')}
            disabled={limit === bars.length}
            onClick={() => setIndex(bars[limit].at)}
          >
            <ChevronRightIcon />
          </IconButton>
        </div>
      )}
      <div
        ref={chart}
        className="min-w-0 select-none pb-2"
        onPointerLeave={() => setDrag(null)}
        onPointerCancel={() => setDrag(null)}
      >
        <div className="relative flex w-full">
          {page.map(({ at, numbers, last }, i) => {
            const day = data.daily[at].day
            return (
              <Button
                key={day}
                variant="ghost"
                aria-label={
                  day + (grouped ? ' – ' + data.daily[last].day : '') + ' · ' + format(numbers)
                }
                className="h-auto min-w-14 flex-1 flex-col gap-1 px-0 text-caption tabular-nums aria-pressed:bg-muted"
                aria-pressed={index >= at && index <= last}
                onPointerDown={(e) => {
                  if (e.pointerType === 'mouse' && data.daily.length > 7) setDrag(i)
                }}
                onPointerUp={() => {
                  if (drag !== null && drag !== i)
                    range(page[Math.min(drag, i)].at, page[Math.max(drag, i)].last)
                  setDrag(null)
                }}
                onPointerEnter={() => setIndex(at)}
                onFocus={() => setIndex(at)}
                onClick={() => {
                  if (grouped) range(at, last)
                  else setIndex(at)
                }}
              >
                {metric === 'status' ? (
                  <span className="flex gap-1">
                    {numbers.map((n, j) => (
                      <span key={visible[j]} className="flex flex-col items-center gap-1">
                        <span className="max-w-6 whitespace-normal break-all">{n ?? '—'}</span>
                        <span className="flex h-24 w-4 items-center justify-center">
                          <progress
                            aria-hidden="true"
                            className={[
                              styles.bar,
                              'h-4 w-24 shrink-0 -rotate-90',
                              visible[j] === 'failed'
                                ? 'text-status-danger-text'
                                : 'text-primary-strong-text',
                            ].join(' ')}
                            value={n ?? 0}
                            max={max || 1}
                          />
                        </span>
                      </span>
                    ))}
                  </span>
                ) : (
                  <span aria-hidden="true" className="h-24" />
                )}
                <span>{day.slice(5)}</span>
                {grouped && <span>– {data.daily[last].day.slice(5)}</span>}
              </Button>
            )
          })}
          {metric !== 'status' && (
            <TrendLine
              values={page.map((bar) => bar.numbers[0])}
              selected={selectedBar - first}
              min={Math.min(0, ...values)}
              max={max}
            />
          )}
        </div>
      </div>
      {!grouped && open && selected.started > 0 && (
        <Button className="min-h-11" variant="outline" onClick={() => open({ day: selected.day })}>
          {selected.day} · {t('runs')}
        </Button>
      )}
      <details>
        <summary className="cursor-pointer py-3 text-body font-medium">{t('table')}</summary>
        <Table>
          <TableHeader>
            <TableRow>
              {[
                'day',
                'started',
                ...states,
                'p50',
                'p95',
                'first',
                ...(costs ? ['billing'] : []),
              ].map((label) => (
                <TableHead key={label}>{t(label)}</TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {days.map((row) => (
              <TableRow key={row.day}>
                <TableCell>
                  {open && row.started ? (
                    <Button
                      variant="link"
                      className="min-h-11"
                      onClick={() => open({ day: row.day })}
                    >
                      {row.day}
                    </Button>
                  ) : (
                    row.day
                  )}
                </TableCell>
                <TableCell>
                  {row.coverage === 'not_collected' ? t('beforeCollection') : row.started}
                </TableCell>
                {states.map((status) => (
                  <TableCell key={status}>
                    {row.coverage === 'not_collected' ? '—' : row.outcomes[status]}
                  </TableCell>
                ))}
                <TableCell>{ms(row.latency_ms.p50)}</TableCell>
                <TableCell>
                  {ms(row.latency_ms.p95)} ·{' '}
                  {t('samples', {
                    count: row.latency_ms.sample_count,
                    missing: row.latency_ms.missing_count,
                  })}
                </TableCell>
                <TableCell>
                  {ms(row.ttft_ms.p50)} ·{' '}
                  {t('samples', {
                    count: row.ttft_ms.sample_count,
                    missing: row.ttft_ms.missing_count,
                  })}
                </TableCell>
                {costs && <TableCell>{usd(costs[row.day])}</TableCell>}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </details>
    </Panel>
  )
}
