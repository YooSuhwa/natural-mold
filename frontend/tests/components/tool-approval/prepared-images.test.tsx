import { vi } from 'vitest'
import { NextIntlClientProvider } from 'next-intl'
import en from '../../../messages/en.json'
import ko from '../../../messages/ko.json'
import { PreviewApprovalNotice, ThreadScope } from '@/components/chat/approval-navigation'
import { PreparedImages } from '@/components/approvals/prepared-images'
import { apiFetch } from '@/lib/api/client'
import { blocksInputRetry, recoveryErrorCode } from '@/lib/chat-runs/recovery-error'
import { act, fireEvent } from '@testing-library/react'
import { render, screen } from '../../test-utils'

vi.mock('@/lib/api/client', () => ({ apiFetch: vi.fn() }))
vi.mock('@assistant-ui/react', () => ({
  useAuiState: (selector: (state: unknown) => unknown) =>
    selector({
      thread: {
        messages: [
          {
            role: 'assistant',
            content: [
              { type: 'tool-call', toolName: 'prepare_image_batch', toolCallId: 'prepare' },
            ],
          },
        ],
      },
    }),
}))
const preview = {
  batch_id: 'pair',
  digest: 'digest',
  cost: {
    action_index: 0,
    provider: 'fixture',
    model: 'gpt-image-2',
    items: [
      { summary: '전경', max: '0.04000000' },
      { summary: '주차 안내', max: '0.04000000' },
    ],
    max_total: '0.08000000',
    currency: 'USD',
    reference_files: [],
    allow_session: false,
    expires_at: new Date(Date.now() + 60000).toISOString(),
  },
}

beforeEach(() => {
  vi.mocked(apiFetch).mockReset()
})

it.each([
  ['ko', ko],
  ['en', en],
] as const)(
  'shows the %s preview shortcut only while a quote is actionable',
  async (locale, messages) => {
    const request = vi
      .mocked(apiFetch)
      .mockResolvedValueOnce(preview)
      .mockRejectedValueOnce(new Error('stale'))
    const close = vi.fn()
    const labels = messages.chat.approval
    render(
      <NextIntlClientProvider locale={locale} messages={messages} timeZone="Asia/Seoul">
        <ThreadScope conversationId="chat">
          <PreparedImages runId="actual-run" />
        </ThreadScope>
        <PreviewApprovalNotice conversationId="chat" onClose={close} />
      </NextIntlClientProvider>,
    )
    expect(screen.queryByText(labels.goToOffer)).toBeNull()
    const jump = await screen.findByRole('button', { name: labels.goToOffer })
    expect(screen.getByText(labels.previewOffer)).toBeVisible()
    expect(screen.queryByText(labels.approvalRequired)).toBeNull()
    fireEvent.click(jump)
    expect(close).toHaveBeenCalledOnce()
    expect(request).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: labels.priorAllow }))
    expect(screen.queryByText(labels.goToOffer)).toBeNull()
    expect(await screen.findByRole('alert')).toHaveTextContent(labels.priorFailed)
    expect(screen.queryByText(labels.goToOffer)).toBeNull()
  },
)

it('only submits the displayed batch digest once and handles a concurrent claim', async () => {
  const request = vi
    .mocked(apiFetch)
    .mockResolvedValueOnce(preview)
    .mockRejectedValueOnce(new Error('stale'))
  render(<PreparedImages runId="actual-run" />)
  const confirm = await screen.findByRole('button', { name: /두 장의 전송/ })
  expect(screen.getByText(/0.08달러/)).toBeVisible()
  fireEvent.click(confirm)
  fireEvent.click(confirm)
  expect(await screen.findByRole('alert')).toHaveTextContent('미리 허용하지 못했어요')
  expect(request).toHaveBeenCalledTimes(2)
  expect(request).toHaveBeenLastCalledWith('/api/approvals/runs/actual-run/prepared-images', {
    method: 'POST',
    body: JSON.stringify({ batch_id: 'pair', digest: 'digest' }),
  })
})
it.each(['skill_provider_unknown', 'skill_save_pending'])('blocks replay for %s', (code) => {
  expect(blocksInputRetry(recoveryErrorCode(code))).toBe(true)
})
it.each([{ items: [] }, { expires_at: '2020-01-01T00:00:00Z' }])(
  'does not render an expired or incomplete quote %j',
  async (change) => {
    vi.mocked(apiFetch).mockResolvedValueOnce({ ...preview, cost: { ...preview.cost, ...change } })
    await act(async () => {
      render(<PreparedImages runId="actual-run" />)
    })
    expect(screen.queryByRole('button')).toBeNull()
  },
)
