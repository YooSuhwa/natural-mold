import { describe, expect, it } from 'vitest'
import { checkCapture, examples } from '../e2e/captures/shareable.cjs'

function captureRoot(text, fields = []) {
  return {
    evaluate: (read) =>
      read({
        innerText: text,
        matches: () => false,
        querySelectorAll: () => fields,
      }),
  }
}

describe('shareable screenshots', () => {
  it.each([
    'E2E Organization',
    'E2E_HITL_MULTI',
    'e2e_ui_data_demo',
    'examples/e2e-docx.json',
    'Verify User',
    'Verify Agent',
    'Fix Hero Subtitle',
    'chat.approval.approve',
  ])('rejects %s', async (label) => {
    await expect(checkCapture(captureRoot(label))).rejects.toThrow('Unexpected text')
  })

  it('checks the displayed value or placeholder and ignores hidden fields', async () => {
    const field = { getClientRects: () => [{}], checkVisibility: () => true }
    const screen = (props) => checkCapture(captureRoot('', [{ ...field, ...props }]))
    await expect(screen({ value: 'Verify User' })).rejects.toThrow('Unexpected text')
    await expect(screen({ placeholder: 'Placeholder' })).rejects.toThrow('Unexpected text')
    await screen({ value: '김서윤', placeholder: 'Placeholder' })
    await screen({ value: 'E2E', checkVisibility: () => false })
  })

  it.each(['en', 'ko'])('accepts the %s examples', async (locale) => {
    const { tour, ...copy } = examples[locale]
    await checkCapture(captureRoot([...Object.values(copy), ...Object.values(tour ?? {})].join('\n')))
  })
})
