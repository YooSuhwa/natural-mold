import { expect, it, vi } from 'vitest'
import { apiUpload } from '../client'
import { uploadFile } from '../uploads'
import { MoldyAttachmentAdapter } from '@/lib/chat/attachment-adapter'

vi.mock('../client', () => ({
  apiUpload: vi.fn(async () => ({
    id: crypto.randomUUID(),
    mime_type: 'text/plain',
    filename: 'book.txt',
  })),
}))

it('binds a main attachment to the execution and displayed revision without changing normal uploads', async () => {
  const scope = { conversationId: crypto.randomUUID(), accessRevision: 'e'.repeat(64) }
  const file = new File(['Wednesday'], 'book.txt', { type: 'text/plain' })
  const adapter = new MoldyAttachmentAdapter(scope)
  await adapter.send(await adapter.add({ file }))
  await uploadFile(file)
  const [[path, main], [, normal]] = vi.mocked(apiUpload).mock.calls
  expect(path).toBe('/api/uploads')
  expect(main.get('moldy_conversation_id')).toBe(scope.conversationId)
  expect(main.get('moldy_access_revision')).toBe(scope.accessRevision)
  expect(Array.from(normal.keys())).toEqual(['file'])
})
