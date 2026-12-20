import { expect, it, vi } from 'vitest'
import { fixtureRunInput } from '../e2e/helpers/ag-ui-run-receipt'

vi.mock('../e2e/fixtures', () => ({}))

it('uses one web command ID for the run and user message even with numeric UUIDs', () => {
  const random = vi
    .spyOn(crypto, 'randomUUID')
    .mockReturnValueOnce('82e5f813-c579-409d-b322-edef0a98dd7c')
    .mockReturnValueOnce('deadcafe-abcd-4bad-8fac-a01012345678')
  try {
    const first = fixtureRunInput('thread', 'first')
    const second = fixtureRunInput('thread', 'second')
    for (const input of [first, second]) {
      expect(input.runId).toMatch(/^moldy-[a-z]{32}$/)
      expect(input.messages).toMatchObject([{ role: 'user', id: input.runId }])
    }
    expect(first.runId).not.toBe(second.runId)
  } finally {
    random.mockRestore()
  }
})
