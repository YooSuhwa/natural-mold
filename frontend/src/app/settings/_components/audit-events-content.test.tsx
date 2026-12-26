import { afterEach, describe, expect, it, vi } from 'vitest'

import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { AuditEventsContent } from './audit-events-content'

const download = vi.hoisted(() => vi.fn())
const audit = vi.hoisted(() => vi.fn(() => ({ data: { pages: [] }, isError: false })))
const reportError = vi.hoisted(() => vi.fn())

vi.mock('@/lib/hooks/use-api-object-url', () => ({ downloadApiFile: download }))
vi.mock('sonner', () => ({ toast: { error: reportError } }))
vi.mock('@/lib/hooks/use-audit-events', () => ({
  useAuditEvents: audit,
}))

afterEach(() => {
  vi.clearAllMocks()
})

describe('에이전트 대장', () => {
  it.each(['mine', 'all'] as const)(
    '회사 감사 기록 이외에는 대장 단추를 표시하지 않는다 (%s)',
    (scope) => {
      render(<AuditEventsContent scope={scope} />)
      expect(screen.queryByRole('button', { name: /에이전트 대장/ })).not.toBeInTheDocument()
    },
  )

  it('회사 감사 기록에 접근할 수 없으면 대장 단추를 숨긴다', () => {
    audit.mockReturnValueOnce({ data: { pages: [] }, isError: true })
    render(<AuditEventsContent scope={{ tenantId: 'example' }} />)
    expect(screen.queryByRole('button', { name: /에이전트 대장/ })).not.toBeInTheDocument()
  })

  it('내려받는 중에는 중복 요청을 막는다', async () => {
    const user = userEvent.setup()
    const pending = Promise.withResolvers<void>()
    download.mockReturnValueOnce(pending.promise)
    render(<AuditEventsContent scope={{ tenantId: 'example' }} />)
    const button = screen.getByRole('button', { name: '에이전트 대장 내려받기 (CSV)' })
    await user.click(button)
    await waitFor(() => expect(button).toBeDisabled())
    pending.resolve()
    await waitFor(() => expect(button).toBeEnabled())
  })

  it('내려받지 못하면 다시 시도할 수 있다', async () => {
    const user = userEvent.setup()
    download.mockRejectedValueOnce(new Error('unavailable')).mockResolvedValueOnce(undefined)
    render(<AuditEventsContent scope={{ tenantId: 'example' }} />)
    const button = screen.getByRole('button', { name: '에이전트 대장 내려받기 (CSV)' })
    await user.click(button)
    await waitFor(() =>
      expect(reportError).toHaveBeenCalledWith(
        '에이전트 대장을 내려받지 못했어요. 다시 시도해 주세요.',
      ),
    )
    await waitFor(() => expect(button).toBeEnabled())
    await user.click(button)
    await waitFor(() => expect(download).toHaveLastResolvedWith(undefined))
    expect(download).toHaveBeenLastCalledWith(
      '/api/tenants/example/agent-register',
      'agent-register.csv',
    )
  })
})
