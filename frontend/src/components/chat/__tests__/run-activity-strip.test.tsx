import { afterEach, describe, expect, it, vi } from 'vitest'
import { act } from 'react'
import { render, screen, userEvent } from '../../../../tests/test-utils'
import { RunActivityStrip } from '../run-activity-strip'
import type { RunActivity } from '@/lib/chat/activity-types'

function activity(overrides: Partial<RunActivity>): RunActivity {
  return {
    id: overrides.id ?? 'activity-1',
    runId: overrides.runId ?? 'run-1',
    kind: overrides.kind ?? 'responding',
    status: overrides.status ?? 'running',
    title: overrides.title ?? 'Responding',
    namespace: overrides.namespace ?? [],
    ...overrides,
  }
}

describe('RunActivityStrip', () => {
  afterEach(() => vi.useRealTimers())

  it('renders nothing when there is no semantic activity', () => {
    const { container } = render(<RunActivityStrip activities={[]} />)

    expect(container).toBeEmptyDOMElement()
  })

  it('renders a concise summary and exposes the complete current-run history', async () => {
    render(
      <RunActivityStrip
        activities={[
          activity({ id: 'planning', kind: 'planning', title: 'Planning' }),
          activity({ id: 'tool', kind: 'tool', title: 'web_search' }),
          activity({
            id: 'subagent',
            kind: 'subagent',
            title: 'researcher',
            namespace: ['supervisor', 'researcher'],
          }),
          activity({ id: 'artifact', kind: 'artifact', title: 'Artifact' }),
        ]}
      />,
    )

    expect(screen.getByText('도구 총 1')).toBeInTheDocument()
    expect(screen.getByText('하위 에이전트 총 1')).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: '활동 보기' }))

    expect(screen.getAllByRole('listitem')).toHaveLength(4)
    expect(screen.queryByText('web_search')).not.toBeInTheDocument()
    expect(screen.getByText('웹 검색')).toBeInTheDocument()
    expect(screen.getByText('researcher')).toBeInTheDocument()
    expect(screen.getByText('Artifact')).toBeInTheDocument()
  })

  it('keeps a terminal activity visible without inventing elapsed time', async () => {
    render(
      <RunActivityStrip
        activities={[activity({ id: 'error', kind: 'error', status: 'error', title: 'Error' })]}
      />,
    )

    expect(screen.queryByText('시간 정보 없음')).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: '활동 보기' }))
    expect(screen.getByText('Error')).toBeInTheDocument()
  })

  it('advances the bounded live timer and freezes it at the terminal event', () => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-09-06T00:00:02.000Z'))
    const running = activity({
      id: 'timed-tool',
      kind: 'tool',
      title: 'search',
      startedAt: '2026-09-06T00:00:00.000Z',
    })
    const { rerender } = render(<RunActivityStrip activities={[running]} />)

    expect(screen.queryByText('2초')).toBeNull()
    const status = screen.getByRole('status')
    const speech = status.textContent
    expect(speech).not.toContain('search')
    act(() => {
      vi.advanceTimersByTime(28_000)
    })
    expect(screen.getByText('30초')).toBeInTheDocument()
    expect(status.textContent).toBe(speech)

    rerender(
      <RunActivityStrip
        activities={[
          {
            ...running,
            status: 'complete',
            endedAt: '2026-09-06T00:00:03.500Z',
          },
        ]}
      />,
    )
    expect(screen.getByText('3.5초')).toBeInTheDocument()
    act(() => {
      vi.advanceTimersByTime(5_000)
    })
    expect(screen.getByText('3.5초')).toBeInTheDocument()
  })
})

it('times a live wait without timestamps without persisting it as a run duration', () => {
  vi.useFakeTimers()
  try {
    const running = activity({ id: 'compact', kind: 'compaction', title: 'compaction' })
    const renderStrip = (a: RunActivity) => <RunActivityStrip activities={[{ ...a }]} />
    const { rerender } = render(renderStrip(running))
    const announcement = screen.getByRole('status').textContent
    act(() => vi.advanceTimersByTime(29_000))
    expect(screen.queryByText(/대기 [0-9]/)).toBeNull()
    rerender(renderStrip(running))
    act(() => vi.advanceTimersByTime(1_000))
    expect(screen.getByText('대기 30초')).toBeVisible()
    expect(screen.getByRole('status').textContent).toBe(announcement)
    act(() => vi.advanceTimersByTime(67_000))
    expect(screen.getByText('대기 1분 37초')).toBeVisible()
    const tool = activity({ id: 'run-skill', kind: 'tool', title: 'execute_in_skill' })
    rerender(renderStrip(tool))
    expect(screen.queryByText(/대기 [0-9]/)).toBeNull()
    act(() => vi.advanceTimersByTime(32_000))
    expect(screen.getByText('대기 32초')).toBeVisible()
    rerender(renderStrip({ ...tool, runId: 'next' }))
    expect(screen.queryByText(/대기 [0-9]/)).toBeNull()
    act(() => vi.advanceTimersByTime(32_000))
    rerender(renderStrip({ ...tool, runId: 'next', status: 'complete' }))
    expect(screen.queryByText(/대기 [0-9]/)).toBeNull()
    expect(screen.queryByText('32초')).toBeNull()
  } finally {
    vi.useRealTimers()
  }
})
