import { ESLint } from 'eslint'
import { beforeAll, expect, it } from 'vitest'

const filePath = 'src/components/chat/selector.ts'
const eslint = new ESLint()

beforeAll(async () => {
  const config = await eslint.calculateConfigForFile(filePath)
  expect(config?.rules?.['no-restricted-syntax']).toBeDefined()
})

it('rejects allocating selector results while accepting stored references and scalar projections', async () => {
  const source = [
    'useAuiState(s => ({ id: s.message.id }))',
    'useAuiState(s => { return s.thread.messages.filter(Boolean) })',
    'useAuiState(s => s.thread.messages)',
    'useAuiState(s => s.thread.messages.map(m => m.id).join(","))',
  ].join('\n')
  const [result] = await eslint.lintText(source, { filePath })
  expect(result.fatalErrorCount).toBe(0)
  expect(
    result.messages
      .filter((item) => item.ruleId === 'no-restricted-syntax')
      .map((item) => item.line),
  ).toEqual([1, 2])
})

it('accepts a scalar draft-save status but rejects returning new per-part arrays', async () => {
  const source = [
    'useAuiState(s => { const parts = s.message?.parts ?? []; return indices.some(i => !saved(parts[i]?.result)) })',
    'useAuiState(s => { const parts = s.message?.parts ?? []; return indices.map(i => !saved(parts[i]?.result)) })',
  ].join('\n')
  const [result] = await eslint.lintText(source, { filePath })
  expect(result.fatalErrorCount).toBe(0)
  expect(
    result.messages
      .filter((item) => item.ruleId === 'no-restricted-syntax')
      .map((item) => item.line),
  ).toEqual([2])
})
