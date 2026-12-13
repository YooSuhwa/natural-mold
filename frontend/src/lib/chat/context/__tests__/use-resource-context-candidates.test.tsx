import { renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { expect, it, vi } from 'vitest'
import { documentKeys } from '@/lib/api/document-keys'
import { useResourceContextCandidates } from '../use-resource-context-candidates'

const { capabilities, search } = vi.hoisted(() => ({
  capabilities: vi.fn(),
  search: vi.fn(async () => ({ items: [] })),
}))

vi.mock('@assistant-ui/react', () => ({
  useAuiState: (select: (state: unknown) => unknown) =>
    select({ composer: { text: '@memo', isEditing: true } }),
}))
vi.mock('@/lib/chat/use-document-uploads', () => ({ useDocumentCapabilities: capabilities }))
vi.mock('@/lib/api/artifacts', () => ({ searchDocumentAttachments: search }))
vi.mock('@/lib/hooks/use-conversation-files', () => ({
  useConversationFiles: () => ({
    data: [{ source: 'attached', id: 'local', name: 'memo.txt', mime_type: 'text/plain' }],
  }),
}))
vi.mock('@/lib/hooks/use-artifact-library', () => ({ useArtifactLibrary: () => ({}) }))
vi.mock('@/lib/hooks/use-conversations', () => ({ useGlobalConversationPages: () => ({}) }))

it('limits mentions to local files until enabled and hides cached matches after disabling', () => {
  const client = new QueryClient()
  client.setQueryData(documentKeys.attachments('chat', 'memo'), {
    items: [{ id: 'other', filename: 'memo.md', mime_type: 'text/markdown' }],
  })
  capabilities.mockReturnValue({ data: undefined })
  const { result, rerender, unmount } = renderHook(
    () => useResourceContextCandidates({ conversationId: 'chat' }),
    {
      wrapper: ({ children }: { children: ReactNode }) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    },
  )
  const ids = () => result.current.candidates.map((candidate) => candidate.id)
  expect(ids()).toEqual(['local'])
  expect(search).not.toHaveBeenCalled()
  capabilities.mockReturnValue({ data: { read_v2: true } })
  rerender()
  expect(ids()).toEqual(['other', 'local'])
  expect(search).toHaveBeenCalledTimes(1)
  capabilities.mockReturnValue({ data: { read_v2: false } })
  rerender()
  expect(ids()).toEqual(['local'])
  unmount()
  client.clear()
})
