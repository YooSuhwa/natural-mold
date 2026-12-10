import { beforeEach, expect, it, vi } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { conversationsApi } from '@/lib/api/conversations'
import { downloadTextFile } from '@/lib/chat/conversation-export'
import type { MessagesEnvelope } from '@/lib/types'
import { ExportDialog } from '../export-dialog'

vi.mock('@/lib/api/conversations')
vi.mock('@/lib/chat/conversation-export', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/chat/conversation-export')>()),
  downloadTextFile: vi.fn(),
}))

function envelope(content: string): MessagesEnvelope {
  return {
    export_title: 'Safe title',
    messages: [
      {
        id: 'message',
        role: 'user',
        conversation_id: 'c1',
        content,
        created_at: '2026-11-28T00:00:00Z',
        tool_calls: null,
        tool_call_id: null,
      },
    ],
  }
}

beforeEach(() => vi.resetAllMocks())

it.each(['Markdown', 'JSON'])('downloads a fresh viewer projection as %s', async (format) => {
  vi.mocked(conversationsApi.exportMessages)
    .mockResolvedValueOnce(envelope('outdated snapshot'))
    .mockResolvedValueOnce(envelope('sanitized text'))
  render(<ExportDialog open onOpenChange={vi.fn()} conversationId="c1" />)
  await userEvent.click(await screen.findByRole('button', { name: new RegExp(format) }))
  await waitFor(() => expect(downloadTextFile).toHaveBeenCalledTimes(1))
  const [content] = vi.mocked(downloadTextFile).mock.calls[0]
  expect(content).toContain('sanitized text')
  expect(content).not.toContain('outdated snapshot')
  expect(conversationsApi.messagesEnvelope).not.toHaveBeenCalled()
})

it('does not download a previously authorized response after access changes', async () => {
  vi.mocked(conversationsApi.exportMessages)
    .mockResolvedValueOnce(envelope('older authorization'))
    .mockRejectedValueOnce(new Error('Conversation not found'))
  render(<ExportDialog open onOpenChange={vi.fn()} conversationId="c1" />)
  await userEvent.click(await screen.findByRole('button', { name: /JSON/ }))
  await waitFor(() => expect(screen.queryByRole('button', { name: /JSON/ })).toBeNull())
  expect(downloadTextFile).not.toHaveBeenCalled()
})
