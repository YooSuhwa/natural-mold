import { vi, expect, it } from 'vitest'
import { render, screen, waitFor } from '../../test-utils'
import {
  ConversationRecipient,
  VerifiedConversationTitle,
} from '@/components/shared/conversation-recipient'
const get = vi.hoisted(() => vi.fn())
vi.mock('@/lib/auth/session', () => ({
  useSession: () => ({ isSuccess: true, data: { id: 'owner' } }),
}))
vi.mock('@/lib/api/conversations', () => ({ conversationsApi: { get } }))
const id = '43210000-0000-4000-8000-000000000000'
it('uses the live destination and refuses stale, inaccessible and mismatched titles', async () => {
  get
    .mockResolvedValueOnce({ id, title: '연간 계획' })
    .mockRejectedValueOnce(new Error('private'))
    .mockResolvedValueOnce({ id: 'other', title: '숨김' })
  const view = render(<ConversationRecipient id={id} />)
  expect(await screen.findByText('받는 대화 · 연간 계획')).toBeVisible()
  view.rerender(<VerifiedConversationTitle id={id} />)
  await waitFor(() => expect(get).toHaveBeenCalledTimes(2))
  expect(document.body).not.toHaveTextContent('연간 계획')
  view.rerender(<ConversationRecipient id={id} />)
  await waitFor(() => expect(get).toHaveBeenCalledTimes(3))
  expect(document.body).not.toHaveTextContent('숨김')
})
