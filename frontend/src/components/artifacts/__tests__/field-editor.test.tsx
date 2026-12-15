import { expect, it, vi } from 'vitest'
import { render, screen, userEvent } from '../../../../tests/test-utils'
import type { ArtifactSummary } from '@/lib/types'
import { FieldEditor } from '../field-editor'
import { DocumentEditorHost } from '../document-panel'

vi.mock('@/lib/chat/use-document-uploads', () => ({
  useDocumentCapabilities: () => ({
    data: {
      revisions: true,
      editor_protocol: 1,
      editors: { docx: { operations: ['field_edit'], max_bytes: 500 } },
    },
  }),
}))
vi.mock('@/lib/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/api/client')>()),
  apiFetch: async () => ({
    sha256: 'same',
    version_id: 'vid',
    fields: [{ index: 0, kind: 'word', run: 1, slide: 1, value: '서울' }],
  }),
}))

it('keeps unsaved Word edits when the rail switches to a mobile overlay', async () => {
  const artifact = {
    id: 'a',
    conversation_id: 'c',
    extension: 'docx',
    version_id: 'vid',
    display_name: '확인.docx',
    size_bytes: 400,
    sha256: 'same',
  } as ArtifactSummary
  function Layout({ mobile }: { mobile: boolean }) {
    return (
      <DocumentEditorHost>
        <FieldEditor key={String(mobile)} artifact={artifact} target="c" />
      </DocumentEditorHost>
    )
  }
  const user = userEvent.setup()
  const view = render(<Layout mobile={false} />)
  await user.click(screen.getByRole('button', { name: /항목 편집|Edit fields/i }))
  await user.type(await screen.findByDisplayValue('서울'), '특별시')
  view.rerender(<Layout mobile />)
  expect(screen.getByDisplayValue('서울특별시')).toBeVisible()
})
