import { describe, expect, it } from 'vitest'
import { render, screen } from '../../../../../tests/test-utils'
import { ChartCard } from '../chart-card'

const SERIES = [
  { label: 'Mon', value: 12 },
  { label: 'Tue', value: 19 },
  { label: 'Wed', value: 7 },
]

describe('ChartCard', () => {
  it('renders a bar chart with title, axis labels, and a rect per point', () => {
    const { container } = render(
      <ChartCard chartType="bar" series={SERIES} title="주간" xLabel="요일" yLabel="건수" />,
    )
    const card = screen.getByTestId('data-ui-chart')
    expect(card).toHaveAttribute('data-chart-type', 'bar')
    expect(screen.getByText('주간')).toBeInTheDocument()
    expect(screen.getByText('요일')).toBeInTheDocument()
    expect(screen.getByText('Mon')).toBeInTheDocument()
    expect(container.querySelectorAll('rect')).toHaveLength(SERIES.length)
  })

  it('associates each description with its own chart', () => {
    render(
      <>
        <ChartCard chartType="bar" series={SERIES} title="주간" />
        <ChartCard chartType="line" series={[{ label: 'Apr', value: 42 }]} title="월별" />
      </>,
    )
    expect(screen.getByRole('img', { name: '주간' })).toHaveAccessibleDescription(
      'Mon 12, Tue 19, Wed 7',
    )
    expect(screen.getByRole('img', { name: '월별' })).toHaveAccessibleDescription('Apr 42')
  })

  it('renders a line chart as a polyline + point circles', () => {
    const { container } = render(<ChartCard chartType="line" series={SERIES} />)
    expect(screen.getByTestId('data-ui-chart')).toHaveAttribute('data-chart-type', 'line')
    expect(container.querySelectorAll('polyline')).toHaveLength(1)
    expect(container.querySelectorAll('circle')).toHaveLength(SERIES.length)
  })

  it('renders an empty state when the series is empty', () => {
    render(<ChartCard chartType="bar" series={[]} />)
    expect(screen.getByTestId('data-ui-chart-empty')).toBeInTheDocument()
  })
})

describe('signed numeric charts', () => {
  const observations = [
    { label: '봄', value: 12.5 },
    { label: '여름', value: -3.2 },
    { label: '가을', value: 0 },
  ]
  const num = (el: Element, key: string) => Number(el.getAttribute(key))

  it('preserves signs and fits complete bars inside the plot', () => {
    render(<ChartCard title="증감" chartType="bar" series={observations} />)
    const plot = screen.getByRole('img', { name: '증감' })
    const [positive, negative, zero] = Array.from(plot.querySelectorAll('rect'))
    expect(num(negative, 'height')).toBeGreaterThan(0)
    expect(num(negative, 'y')).toBeCloseTo(num(positive, 'y') + num(positive, 'height'))
    expect(num(negative, 'height') / num(positive, 'height')).toBeCloseTo(3.2 / 12.5)
    expect(num(zero, 'height')).toBe(0)
    const width = Number(plot.getAttribute('viewBox')?.split(' ')[2])
    for (const bar of plot.querySelectorAll('rect')) {
      expect(num(bar, 'x')).toBeGreaterThanOrEqual(0)
      expect(num(bar, 'x') + num(bar, 'width')).toBeLessThanOrEqual(width)
    }
    for (const { value } of observations)
      expect(screen.getByText(String(value), { selector: 'text' })).toBeInTheDocument()
  })

  it('distinguishes decreases even when all values are below zero', () => {
    render(
      <ChartCard
        title="변동"
        chartType="line"
        series={observations.map((p, i) => ({ ...p, value: -i - 1 }))}
      />,
    )
    const plot = screen.getByRole('img', { name: '변동' })
    const ys = Array.from(plot.querySelectorAll('circle'), (el) => num(el, 'cy'))
    expect(ys[0]).toBeLessThan(ys[1])
    expect(ys[1]).toBeLessThan(ys[2])
    expect(plot.getAttribute('aria-label')).toBe('변동')
  })

  it('keeps a zero-only series finite and includes every original value in the description', () => {
    const series = observations.map((p) => ({ ...p, value: 0 }))
    render(<ChartCard title="현황" chartType="line" series={series} />)
    const plot = screen.getByRole('img', { name: '현황' })
    expect(plot.outerHTML).not.toMatch(/Infinity|NaN/)
    for (const { label } of series)
      expect(plot.querySelector('desc')).toHaveTextContent(label + ' 0')
  })
})
