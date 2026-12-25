import { act, renderHook } from '@testing-library/react'
import { expect, it } from 'vitest'

import { useAgentSettingsDraft } from '@/app/agents/[agentId]/settings/_hooks/use-agent-settings-draft'
import type { Agent } from '@/lib/types'

import { mockAgent } from '../mocks/fixtures'

it('keeps what was read after the model was saved in the dialog', () => {
  const opened: Agent = { ...mockAgent, updated_at: '2026-01-01T00:00:00' }
  const model = { ...mockAgent.model, id: 'chosen' }
  const saved = { ...opened, model, updated_at: '2026-01-02T00:00:00' }
  const readLater = {
    ...saved,
    system_prompt: '다른 사람이 고친 지침',
    updated_at: '2026-01-03T00:00:00',
  }
  const { result, rerender } = renderHook(({ agent }) => useAgentSettingsDraft(agent), {
    initialProps: { agent: opened },
  })
  rerender({ agent: readLater })
  act(() => result.current.actions.adoptModel(saved))
  expect(result.current.draft.systemPrompt).toBe('다른 사람이 고친 지침')
  expect(result.current.draft.modelId).toBe('chosen')
  expect(result.current.isDirty).toBe(false)
})
