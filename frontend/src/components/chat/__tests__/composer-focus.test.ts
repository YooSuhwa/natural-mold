import { expect, it } from 'vitest'

import { autoFocusComposerInput } from '../composer-focus'

it('focuses an idle composer and preserves the open export menu when the composer becomes ready again', () => {
  const textarea = document.createElement('textarea')
  const exportItem = document.createElement('button')
  exportItem.setAttribute('role', 'menuitem')
  document.body.append(textarea, exportItem)
  try {
    expect(autoFocusComposerInput(textarea)).toBe(true)
    expect(document.activeElement).toBe(textarea)
    exportItem.focus()
    expect(autoFocusComposerInput(textarea)).toBe(false)
    expect(document.activeElement).toBe(exportItem)
  } finally {
    textarea.remove()
    exportItem.remove()
  }
})
