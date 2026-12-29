import { describe, expect, it, vi } from 'vitest'

import { guardrailsApi } from '@/lib/api/guardrails'

const { apiFetch } = vi.hoisted(() => ({ apiFetch: vi.fn() }))
vi.mock('@/lib/api/client', () => ({ apiFetch }))

describe('conversation review', () => {
  it('uses the selected detection version without changing the feedback payload', async () => {
    const vote = { audit_event_id: 'event', entity: 'EMAIL', correct: true }
    await guardrailsApi.submitGateReview('chat 1', vote, '2026-12-25T10:11:12.345678Z')
    expect(apiFetch).toHaveBeenCalledWith('/api/conversations/chat%201/gate-feedback', {
      method: 'POST',
      headers: { 'If-Match': '"2026-12-25T10:11:12.345678+00:00"' },
      body: JSON.stringify(vote),
    })
  })
})
