import { describe, expect, it, vi } from 'vitest'
import type { TokenUsageBreakdown } from '@/lib/types'
import budget from '../../../../tests/fixtures/member-usage-limits.json'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { ContextWindowGauge } from '../context-window-gauge'

vi.mock('@/lib/hooks/use-my-usage', () => ({
  useMyUsageBudget: () => ({ data: budget, isError: false }),
}))

function usage(over: Partial<TokenUsageBreakdown>): TokenUsageBreakdown {
  return {
    prompt_tokens: 0,
    completion_tokens: 0,
    cache_creation_tokens: 0,
    cache_read_tokens: 0,
    ...over,
  }
}

describe('ContextWindowGauge', () => {
  it('점유량은 prompt_tokens 단독 — cache_*를 더하지 않는다', () => {
    render(
      <ContextWindowGauge
        usage={usage({
          prompt_tokens: 700000,
          cache_creation_tokens: 200000,
          cache_read_tokens: 100000,
        })}
        contextWindow={1000000}
        modelName="claude-sonnet-4-6"
      />,
    )
    const trigger = screen.getByRole('button')
    expect(trigger.textContent).toContain('70%')
    expect(trigger.textContent).not.toContain('100%')
    expect(trigger.textContent).toContain('claude-sonnet-4-6')
  })

  it('< 80%: 중립색(경고색 아님)', () => {
    const { container } = render(
      <ContextWindowGauge usage={usage({ prompt_tokens: 500000 })} contextWindow={1000000} />,
    )
    expect(container.querySelector('.text-status-warn')).toBeNull()
    expect(container.querySelector('.text-status-danger')).toBeNull()
  })

  it('≥ 80%: 경고색(--status-warn)', () => {
    const { container } = render(
      <ContextWindowGauge usage={usage({ prompt_tokens: 850000 })} contextWindow={1000000} />,
    )
    expect(container.querySelector('.text-status-warn')).not.toBeNull()
    expect(container.querySelector('.text-status-danger')).toBeNull()
  })

  it('≥ 95%: 위험색(--status-danger)', () => {
    const { container } = render(
      <ContextWindowGauge usage={usage({ prompt_tokens: 980000 })} contextWindow={1000000} />,
    )
    expect(container.querySelector('.text-status-danger')).not.toBeNull()
  })

  it('한도가 없을 때도 미설정 안내를 일반 텍스트 대비로 표시하고 한도 패널을 열 수 있다', () => {
    render(
      <ContextWindowGauge
        usage={usage({ prompt_tokens: 500000 })}
        contextWindow={null}
        modelName="scripted"
      />,
    )
    const trigger = screen.getByRole('button')
    expect(trigger).toBeInTheDocument()
    expect(trigger).toBeEnabled()
    const unset = screen.getByText('미설정')
    expect(unset.closest('.text-muted-foreground')).toBeInTheDocument()
    expect(unset.closest('[class*="text-muted-foreground/"]')).toBeNull()
    expect(trigger).toHaveAttribute(
      'aria-label',
      '컨텍스트와 사용 한도 열기 · 컨텍스트 크기 미설정',
    )
    expect(trigger.textContent).not.toContain('%')
  })

  it('링을 키보드로 열어 현재 조직의 두 잔액을 읽고 닫는다', async () => {
    const user = userEvent.setup()
    render(<ContextWindowGauge usage={usage({ prompt_tokens: 96000 })} contextWindow={400000} />)
    const ring = screen.getByRole('button', { name: /96,000.*400,000.*24%/ })
    ring.focus()
    await user.keyboard('{Enter}')
    expect(await screen.findByText('$7.50 남음')).toBeVisible()
    expect(screen.getByText('$37.50 남음')).toBeVisible()
    expect(screen.getByRole('link', { name: '설정에서 사용량 보기' })).toHaveAttribute(
      'href',
      '/settings/usage',
    )
    await user.keyboard('{Escape}')
    await waitFor(() => expect(ring).toHaveFocus())
  })

  it('usage null(첫 턴 전): 0%로 빈 상태', () => {
    render(<ContextWindowGauge usage={null} contextWindow={1000000} />)
    expect(screen.getByRole('button').textContent).toContain('0%')
  })
})
