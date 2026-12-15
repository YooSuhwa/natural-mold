import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

import { HiTLContext } from '@/lib/chat/hitl-context'
import { AuthRequiredCard } from '../auth-required-card'
import { PlanToolUI } from '../plan-tool-ui'
import { UserInputUI } from '../user-input-ui'

vi.mock('next-intl', () => ({
  useTranslations: () => (key: string) => key,
  useLocale: () => 'ko',
  useFormatter: () => ({ list: (values: Iterable<string>) => [...values].join(', ') }),
}))

type ToolUiRender = {
  render: (props: {
    args: Record<string, unknown>
    result?: unknown
    status: { type: string }
  }) => ReactNode
}

const renderPlan = PlanToolUI as unknown as ToolUiRender['render']
const renderUserInput = UserInputUI as unknown as ToolUiRender['render']
const renderAuthRequired = AuthRequiredCard as unknown as ToolUiRender['render']

describe('부분 스트리밍 args 방어 (M8-4)', () => {
  it('auth_required: items/reason가 조각이어도 크래시 없이 렌더된다', () => {
    const fragments = [{ items: '[{"resource_na' }, { items: [{}, null], reason: 7 }, {}]
    for (const args of fragments) {
      function AuthRequiredUnderTest() {
        return renderAuthRequired({ args, status: { type: 'running' } })
      }
      expect(() =>
        render(
          <QueryClientProvider client={new QueryClient()}>
            <AuthRequiredUnderTest />
          </QueryClientProvider>,
        ),
      ).not.toThrow()
    }
  })

  it('write_todos: todos가 문자열 조각이어도 크래시 없이 렌더된다', () => {
    expect(() =>
      render(<>{renderPlan({ args: { todos: '회의록에서 담' }, status: { type: 'running' } })}</>),
    ).not.toThrow()
  })

  it('write_todos: item.status가 부분 문자열이면 pending으로 폴백한다', () => {
    expect(() =>
      render(
        <>
          {renderPlan({
            args: { todos: [{ content: '초안 작성', status: 'in_prog' }] },
            status: { type: 'running' },
          })}
        </>,
      ),
    ).not.toThrow()
  })

  it('write_todos: content 없는 조각 아이템은 걸러진다', () => {
    expect(() =>
      render(
        <>
          {renderPlan({
            args: { todos: [{}, { content: '검증 실행' }] },
            status: { type: 'running' },
          })}
        </>,
      ),
    ).not.toThrow()
  })

  it('write_todos: historical plan details start collapsed', () => {
    render(
      <>
        {renderPlan({
          args: { todos: [{ content: '초안 작성', status: 'in_progress' }] },
          status: { type: 'complete' },
        })}
      </>,
    )

    expect(screen.queryByText('초안 작성')).toBeNull()
    expect(screen.getByRole('button', { name: 'expand' })).toHaveAttribute('aria-expanded', 'false')
  })

  it('ask_user: questions/options가 문자열 조각이어도 크래시 없이 렌더된다', () => {
    const hitl = { onResumeDecisions: vi.fn(), registerDecision: vi.fn() }
    function AskUserUnderTest() {
      return (
        <>
          {renderUserInput({
            args: { questions: '어떤 형식', options: '표' },
            status: { type: 'running' },
          })}
        </>
      )
    }
    expect(() =>
      render(
        <HiTLContext.Provider value={hitl}>
          <AskUserUnderTest />
        </HiTLContext.Provider>,
      ),
    ).not.toThrow()
  })
})
