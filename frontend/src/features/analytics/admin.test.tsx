import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { NextIntlClientProvider } from 'next-intl'
import { afterEach, assert, describe, expect, it, vi } from 'vitest'
import en from '../../../messages/en.json'
import ko from '../../../messages/ko.json'
import { AdminView } from './admin'
import type { Report } from './model'

function renderAgent(counts: (number | null)[], locale: 'ko' | 'en' = 'ko') {
  const started = counts.reduce<number>((sum, n) => sum + (n ?? 0), 0)
  const data: Extract<Report, { tab: 'agents' }> = {
    tab: 'agents',
    as_of: '2026-12-20T05:00:00Z',
    window: {
      period: '7d',
      timezone: 'Asia/Seoul',
      from: '2026-12-14',
      to_exclusive: '2026-12-21',
    },
    scope: { kind: 'org', org_id: 'o', tenant_id: 't' },
    organizations: [{ id: 'o', name: 'Team' }],
    can_edit: false,
    can_tenant: false,
    next_cursor: null,
    total: 1,
    items: [
      {
        id: 'a',
        name: 'Atlas',
        org_id: 'o',
        organization: 'Team',
        started,
        trend: counts.map((value, i) => ({ day: `2026-12-${14 + i}`, started: value })),
        outcomes: {
          completed: started,
          failed: 0,
          interrupted: 0,
          canceled: 0,
          running: 0,
          canceling: 0,
          stale: 0,
        },
        pending_approval_within_interrupted: 0,
        success: { value: started ? 1 : null, numerator: started, denominator: started },
        latency_ms: { sample_count: 0, missing_count: started, p50: null, p95: null },
        ttft_ms: { sample_count: 0, missing_count: started, p50: null },
        cost: null,
        recent: null,
      },
    ],
  }
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  render(
    <NextIntlClientProvider messages={locale === 'en' ? en : ko} locale={locale}>
      <AdminView data={data} query={new URLSearchParams()} navigate={vi.fn()} />
    </NextIntlClientProvider>,
  )
  return screen.getByRole('listitem')
}

afterEach(() => vi.restoreAllMocks())

describe('agent list daily values', () => {
  it.each([0, 1, 12])(
    'shows the only measured date and its %i runs without a lone dot',
    (count) => {
      const row = renderAgent([null, null, null, null, null, null, count])
      const summary = row.querySelector('summary')
      assert.isNotNull(summary)
      const label = within(summary).getByText('날짜별 수치 보기')
      expect(label.closest('.sr-only')).toBeNull()
      expect(summary).toHaveTextContent(`2026-12-20 · ${count}건`)
      expect(row.querySelector('canvas')).toBeNull()
    },
  )

  it('distinguishes an entirely uncollected period from a measured zero', () => {
    const row = renderAgent([null, null, null, null, null, null, null])
    const summary = row.querySelector('summary')
    expect(summary).toHaveTextContent('수집 전')
    expect(summary).not.toHaveTextContent('0건')
    expect(row.querySelector('canvas')).toBeNull()
  })

  it('shows no measurements without an empty disclosure if there are no dates', () => {
    const row = renderAgent([])
    expect(within(row).getByText('측정값 없음')).toBeVisible()
    expect(row.querySelector('details')).toBeNull()
  })

  it('uses the measured date even when it is not the last date and reads one run in English', () => {
    const row = renderAgent([null, 1, null], 'en')
    const summary = row.querySelector('summary')
    expect(summary).toHaveTextContent('Show daily values')
    expect(summary).toHaveTextContent(/2026-12-15 · 1 run$/)
    expect(within(row).getByText('1 run', { selector: 'dd' })).toBeInTheDocument()
  })

  it('keeps the chart and makes daily values reachable from the agent link', async () => {
    const user = userEvent.setup()
    const row = renderAgent([null, 0, 2], 'en')
    const summary = row.querySelector('summary')
    assert.isNotNull(summary)
    expect(summary).toHaveTextContent('Atlas · Started runs')
    expect(within(summary).getByText('Show daily values').closest('.sr-only')).toBeNull()
    expect(summary.querySelector('canvas')).toHaveAttribute('aria-hidden', 'true')
    within(row).getByRole('link').focus()
    await user.tab()
    await waitFor(() => expect(summary).toHaveFocus())
    await user.click(summary)
    const days = within(row).getByLabelText('Started runs')
    expect(days).toBeVisible()
    expect(
      within(days)
        .getAllByRole('definition')
        .map((item) => item.textContent),
    ).toEqual(['Before collection', '0 runs', '2 runs'])
    await user.tab()
    await waitFor(() => expect(days).toHaveFocus())
  })

  it('restores focus to the agent link on return, before the daily disclosure', async () => {
    const prior = window.history.state
    vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
    try {
      window.history.replaceState({ analyticsReturn: { id: 'performance-a', top: 0 } }, '')
      const row = renderAgent([null, 1])
      await waitFor(() => expect(within(row).getByRole('link', { name: 'Atlas' })).toHaveFocus())
      expect(row.querySelector('details')).not.toHaveAttribute('open')
    } finally {
      window.history.replaceState(prior, '')
    }
  })
})
