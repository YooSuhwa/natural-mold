import { fireEvent } from '@testing-library/react'
import { render, screen, waitFor } from '../../../../../tests/test-utils'
import { VerifiedMemoryChange } from '../memory-review'
import { memoryApi } from '@/lib/api/memory'
import type { MemoryProposal } from '@/lib/types'
import { beforeEach, expect, it, vi } from 'vitest'
vi.mock('@/lib/api/memory', () => ({
  memoryApi: { getProposal: vi.fn(), approveProposal: vi.fn(), rejectProposal: vi.fn() },
}))
const id = '50000000-0000-4000-8000-000000000000'
const props = { id, conversationId: 'c', userId: 'u', runId: 'r', scope: 'user' as const }
const proposal = {
  id,
  conversation_id: 'c',
  user_id: 'u',
  source_run_id: 'r',
  scope: 'user',
  status: 'pending',
  content: '한국어로 답변',
  action: 'create',
} as MemoryProposal
beforeEach(() => vi.resetAllMocks())
it.each([
  { user_id: 'wrong' },
  { conversation_id: 'other' },
  { source_run_id: 'other' },
  { scope: 'agent' },
  { id: 'wrong' },
  { status: 'expired' },
])('does not expose a mismatched proposal %o', async (mismatch) => {
  vi.mocked(memoryApi.getProposal).mockResolvedValue({ ...proposal, ...mismatch } as MemoryProposal)
  render(<VerifiedMemoryChange {...props} />)
  expect(
    await screen.findByText('민감한 내용이 가려졌거나 현재 제안을 확인할 수 없어요.'),
  ).toBeVisible()
  expect(document.body).not.toHaveTextContent(proposal.content)
  expect(screen.queryByRole('button')).toBeNull()
})
it('keeps revoked proposals hidden', async () => {
  vi.mocked(memoryApi.getProposal).mockRejectedValue(new Error('private'))
  render(<VerifiedMemoryChange {...props} />)
  await screen.findByText('민감한 내용이 가려졌거나 현재 제안을 확인할 수 없어요.')
  expect(document.body).not.toHaveTextContent('private')
  expect(screen.queryByRole('button')).toBeNull()
})
it.each(['approve', 'reject'] as const)(
  'submits a confirmed choice once for %s',
  async (choice) => {
    vi.mocked(memoryApi.getProposal)
      .mockResolvedValueOnce(proposal)
      .mockResolvedValue({ ...proposal, status: choice === 'approve' ? 'approved' : 'rejected' })
    const request = choice === 'approve' ? memoryApi.approveProposal : memoryApi.rejectProposal
    vi.mocked(memoryApi.approveProposal).mockResolvedValue({
      proposal: { ...proposal, status: 'approved' },
      memory: null,
    })
    vi.mocked(memoryApi.rejectProposal).mockResolvedValue({ ...proposal, status: 'rejected' })
    render(<VerifiedMemoryChange {...props} />)
    const control = await screen.findByRole('button', {
      name: choice === 'approve' ? '저장' : '거절',
    })
    fireEvent.click(control)
    fireEvent.click(control)
    await waitFor(() => expect(request).toHaveBeenCalledTimes(1))
    expect(request).toHaveBeenCalledWith(id)
    await waitFor(() => expect(screen.queryByRole('button')).toBeNull())
  },
)
