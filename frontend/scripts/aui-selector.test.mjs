import { ESLint } from 'eslint'
import { expect, it } from 'vitest'

it('rejects allocating selector results while accepting stored references and scalar projections', async () => {
  const eslint = new ESLint()
  const source = [
    'useAuiState(s => ({ id: s.message.id }))',
    'useAuiState(s => { return s.thread.messages.filter(Boolean) })',
    'useAuiState(s => s.thread.messages)',
    'useAuiState(s => s.thread.messages.map(m => m.id).join(","))',
  ].join('\n')
  const [result] = await eslint.lintText(source, { filePath: 'src/components/chat/selector.ts' })
  expect(
    result.messages
      .filter((item) => item.ruleId === 'no-restricted-syntax')
      .map((item) => item.line),
  ).toEqual([1, 2])
})
