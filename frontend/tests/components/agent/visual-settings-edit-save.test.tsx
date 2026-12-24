import { describe, expect, it, vi } from 'vitest'

import { VisualSettingsFlow } from '@/components/agent/visual-settings/visual-settings-flow'
import type { Agent, AgentUpdateRequest, ModelParams } from '@/lib/types'

import { render, screen, userEvent, waitFor } from '../../test-utils'

const { updateAgent, unused } = vi.hoisted(() => ({
  updateAgent: vi.fn<(request: AgentUpdateRequest, version?: string) => Promise<unknown>>(),
  unused: { mutate: vi.fn(), mutateAsync: vi.fn(), isPending: false },
}))

vi.mock('@/lib/hooks/use-agents', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/lib/hooks/use-agents')>()),
  useUpdateAgent: (_id: string, version?: string) => ({
    mutateAsync: (request: AgentUpdateRequest) => updateAgent(request, version),
    isPending: false,
  }),
  useCreateAgent: () => unused,
}))
vi.mock('@/lib/hooks/use-triggers', () => ({
  useCreateTrigger: () => unused,
  useUpdateTrigger: () => unused,
  useDeleteTrigger: () => unused,
}))
vi.mock('@xyflow/react', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@xyflow/react')>()),
  ReactFlow: ({ nodes }: { nodes: { id: string; data: Record<string, unknown> }[] }) => {
    const agent = nodes.find((node) => node.id === 'agent')?.data
    const update = agent?.onUpdate as (values: object) => void
    return <button onClick={() => update({ ...agent, description: '' })}>설명 지우기</button>
  },
}))

const MODEL_PARAMS: ModelParams & { recursion_limit: number } = {
  temperature: 0.4,
  top_p: 0.9,
  max_tokens: 2048,
  recursion_limit: 50,
}

const AGENT: Agent = {
  id: 'agent-1',
  runtime_name: 'agent_1',
  identity_mode: 'per_user',
  name: 'Research Agent',
  description: null,
  system_prompt: 'You are a researcher.',
  model: { id: 'model-primary', display_name: 'GPT-4o mini' },
  tools: [],
  mcp_tools: [],
  skills: [],
  sub_agents: [],
  status: 'active',
  is_favorite: false,
  model_params: MODEL_PARAMS,
  middleware_configs: [
    { type: 'human_in_the_loop', params: { interrupt_on: { web_search: true } } },
    { type: 'model_call_limit', params: { run_limit: 5 } },
  ],
  template_id: null,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
  image_url: null,
  opener_questions: null,
  llm_credential_id: null,
  unread_count: 0,
  model_fallback_ids: null,
  runtime_policy: null,
  runtime_policy_effective: {
    version: 1,
    filesystem: { mode: 'artifact_write' },
    todo: { enabled: true },
    summarization: { mode: 'auto' },
  },
  runtime_policy_source: 'legacy_compat',
}

describe('visual settings edit save', () => {
  it('sends back the middleware params and model params the canvas cannot show', async () => {
    updateAgent.mockResolvedValue(AGENT)
    const user = userEvent.setup()
    render(
      <VisualSettingsFlow agent={AGENT} agentId="agent-1" models={[]} tools={[]} skills={[]} />,
    )

    await user.click(screen.getByRole('button', { name: '저장' }))

    await waitFor(() => expect(updateAgent).toHaveBeenCalledTimes(1))
    const request = updateAgent.mock.calls[0][0]
    expect(request.middleware_configs).toEqual(AGENT.middleware_configs)
    expect(request.middleware_configs?.[0].params).not.toBe(AGENT.middleware_configs[0].params)
    expect(request.model_params).toEqual(MODEL_PARAMS)
  })

  it('clears the description only in the version it opened, so a newer one is not erased', async () => {
    updateAgent.mockClear()
    const user = userEvent.setup()
    const agent = { ...AGENT, description: 'Old description' }
    render(
      <VisualSettingsFlow agent={agent} agentId="agent-1" models={[]} tools={[]} skills={[]} />,
    )

    await user.click(screen.getByRole('button', { name: '설명 지우기' }))
    await user.click(screen.getByRole('button', { name: '저장' }))

    await waitFor(() => expect(updateAgent).toHaveBeenCalledTimes(1))
    const [request, version] = updateAgent.mock.calls[0]
    expect(request.description).toBe('')
    expect(version).toBe(agent.updated_at)
  })
})
