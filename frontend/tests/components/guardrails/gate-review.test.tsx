import { render, screen, userEvent, waitFor, within } from '../../test-utils'
import { GateReviewScope, MessageGateReview } from '@/features/guardrails/components/gate-review'
import { ApiError } from '@/lib/api/errors'
import { CHAT_GATE_REVIEW } from '@/lib/hooks/use-feature-settings'

const account = vi.hoisted(() => ({ mine: vi.fn() }))
const gate = vi.hoisted(() => ({ getGateReviews: vi.fn(), submitGateReview: vi.fn() }))
vi.mock('@/lib/api/feature-settings', () => ({ featureSettingsApi: account }))
vi.mock('@/lib/api/guardrails', () => ({ guardrailsApi: gate }))

const item = {
  message_id: 'source',
  audit_event_id: 'audit',
  entity: 'EMAIL',
  count: 2,
  correct: null,
  updated_at: '2026-12-24T08:00:00Z',
}

function reviewThread(enabled: boolean) {
  account.mine.mockResolvedValue({ settings: [{ key: CHAT_GATE_REVIEW, value: enabled }] })
  gate.getGateReviews.mockResolvedValue({ items: [item] })
  return render(
    <GateReviewScope userId="owner" conversationId="chat" refreshKey={null}>
      <section aria-label="mine">
        <MessageGateReview messageId="public" wireId="source" />
      </section>
      <section aria-label="other">
        <MessageGateReview messageId="other" />
      </section>
    </GateReviewScope>,
  )
}

describe('GateReviewScope', () => {
  beforeEach(() => vi.clearAllMocks())
  it('keeps opt-out messages unchanged and makes no review request', async () => {
    reviewThread(false)
    await waitFor(() => expect(account.mine).toHaveBeenCalled())
    expect(gate.getGateReviews).not.toHaveBeenCalled()
    expect(screen.queryByRole('button', { name: '맞음' })).toBeNull()
  })

  it('shows a count only on the matching message and saves an editable decision without sending text', async () => {
    reviewThread(true)
    const label = await screen.findByRole('group', { name: '이메일 감지 2건' })
    expect(within(screen.getByRole('region', { name: 'other' })).queryByRole('group')).toBeNull()
    expect(gate.getGateReviews).toHaveBeenCalledWith('chat')
    let version = item.updated_at
    for (const correct of [false, true]) {
      const next = correct ? '2026-12-24T10:00:00Z' : '2026-12-24T09:00:00Z'
      gate.getGateReviews.mockResolvedValue({ items: [{ ...item, correct, updated_at: next }] })
      const button = within(label).getByRole('button', { name: correct ? '맞음' : '틀림' })
      expect(button).toHaveAttribute('aria-pressed', 'false')
      await userEvent.click(button)
      expect(gate.submitGateReview).toHaveBeenCalledWith(
        'chat',
        {
          audit_event_id: 'audit',
          entity: 'EMAIL',
          correct,
        },
        version,
      )
      version = next
      await waitFor(() => expect(button).toHaveAttribute('aria-pressed', 'true'))
    }
  })

  it('reloads the latest vote after a stale change and only sends a second vote on request', async () => {
    reviewThread(true)
    const correct = await screen.findByRole('button', { name: '맞음' })
    const latest = { ...item, correct: false, updated_at: '2026-12-24T12:00:00Z' }
    gate.getGateReviews.mockResolvedValue({ items: [latest] })
    gate.submitGateReview.mockRejectedValueOnce(new ApiError(409, 'stale_version', 'changed'))
    await userEvent.click(correct)
    await waitFor(() =>
      expect(screen.getByRole('button', { name: '틀림' })).toHaveAttribute('aria-pressed', 'true'),
    )
    expect(correct).toHaveAttribute('aria-pressed', 'false')
    await userEvent.click(correct)
    await waitFor(() =>
      expect(gate.submitGateReview).toHaveBeenLastCalledWith(
        'chat',
        { audit_event_id: 'audit', entity: 'EMAIL', correct: true },
        latest.updated_at,
      ),
    )
  })
})
