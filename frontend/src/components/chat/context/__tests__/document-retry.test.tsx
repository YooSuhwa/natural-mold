import { expect, it, vi } from 'vitest'

import { render, screen, userEvent } from '../../../../../tests/test-utils'
import { DocumentRetries, DocumentRetryActions } from '../document-retry'

it('offers only missing file references and preserves the exact artifact version', async () => {
  const file = { kind: 'file', id: crypto.randomUUID(), label: 'receipt.pdf' } as const
  const doc = {
    kind: 'artifact',
    id: crypto.randomUUID(),
    version_id: crypto.randomUUID(),
    label: 'report.docx',
  } as const
  const add = vi.fn()
  render(
    <DocumentRetries value={[file, doc]}>
      <DocumentRetryActions
        selected={[file, { ...doc, version_id: crypto.randomUUID() }]}
        add={add}
      />
    </DocumentRetries>,
  )
  const retry = screen.getByRole('button', { name: /report.docx/ })
  expect(screen.queryByRole('button', { name: /receipt.pdf/ })).toBeNull()
  expect(add).not.toHaveBeenCalled()
  await userEvent.setup().click(retry)
  expect(add).toHaveBeenCalledWith(doc)
})
