import type { Agent, MiddlewareConfigEntry, ModelParams } from '@/lib/types'
import { buildAgentCreateRequest } from '@/lib/agents/build-agent-create-request'
import { isRuntimePolicyCompatibleWithContextWindow } from '@/lib/agents/runtime-policy-validation'
import {
  buildAgentSettingsDraftFromAgent,
  buildAgentUpdateRequest,
  createEmptyAgentSettingsDraft,
  DEFAULT_MAX_TOKENS,
  DEFAULT_TEMPERATURE,
  DEFAULT_TOP_P,
  isAgentSettingsDraftDirty,
  mergeUntouchedAgentSettingsDraft,
  savedSettingsVersion,
  settingsAfterSaving,
  type AgentSettingsDraft,
} from '@/app/agents/[agentId]/settings/_lib/agent-settings-draft'

function makeAgent(overrides: Partial<Agent> = {}): Agent {
  return {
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
    model_params: null,
    middleware_configs: [],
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
    ...overrides,
  }
}

function storedMiddlewareConfigs(): MiddlewareConfigEntry[] {
  return [
    { type: 'human_in_the_loop', params: { interrupt_on: { web_search: true } } },
    { type: 'model_call_limit', params: { run_limit: 5 } },
    { type: 'tool_call_limit', params: { run_limit: 20 } },
  ]
}

describe('agent settings draft helpers', () => {
  it('normalizes nullable agent fields into editable draft defaults', () => {
    const draft = buildAgentSettingsDraftFromAgent(makeAgent())

    expect(draft.description).toBe('')
    expect(draft.fallbackIds).toEqual([])
    expect(draft.selectedMcpToolIds.size).toBe(0)
    expect(draft.openerQuestions).toEqual([])
    expect(draft.temperature).toBe(DEFAULT_TEMPERATURE)
    expect(draft.topP).toBe(DEFAULT_TOP_P)
    expect(draft.maxTokens).toBe(DEFAULT_MAX_TOKENS)
  })

  it('treats MCP tools, fallback ids, and opener questions as dirty fields', () => {
    const baseline = buildAgentSettingsDraftFromAgent(
      makeAgent({
        mcp_tools: [{ id: 'mcp-tool-1', name: 'Repo Search', server_id: 'server-1' }],
        model_fallback_ids: ['model-fallback-a'],
        opener_questions: ['What should I research?'],
      }),
    )

    expect(
      isAgentSettingsDraftDirty(
        { ...baseline, selectedMcpToolIds: new Set(['mcp-tool-2']) },
        baseline,
      ),
    ).toBe(true)
    expect(
      isAgentSettingsDraftDirty({ ...baseline, fallbackIds: ['model-fallback-b'] }, baseline),
    ).toBe(true)
    expect(
      isAgentSettingsDraftDirty(
        { ...baseline, openerQuestions: ['Summarize this document.'] },
        baseline,
      ),
    ).toBe(true)
  })

  it('merges refetched server values only into untouched draft fields', () => {
    const previousBaseline = buildAgentSettingsDraftFromAgent(
      makeAgent({
        name: 'Server Name',
        description: 'Old server description',
        system_prompt: 'Old server prompt',
      }),
    )
    const currentDraft: AgentSettingsDraft = {
      ...previousBaseline,
      name: 'Local edited name',
      selectedMcpToolIds: new Set(['local-mcp-tool']),
    }
    const nextBaseline = buildAgentSettingsDraftFromAgent(
      makeAgent({
        name: 'Refetched server name',
        description: 'New server description',
        system_prompt: 'New server prompt',
        model_params: { temperature: 0.2, top_p: 0.8, max_tokens: 1024 },
        mcp_tools: [{ id: 'server-mcp-tool', name: 'Server MCP', server_id: 'server-1' }],
      }),
    )

    const merged = mergeUntouchedAgentSettingsDraft(currentDraft, previousBaseline, nextBaseline)

    expect(merged.name).toBe('Local edited name')
    expect(Array.from(merged.selectedMcpToolIds)).toEqual(['local-mcp-tool'])
    expect(merged.description).toBe('New server description')
    expect(merged.systemPrompt).toBe('New server prompt')
    expect(merged.temperature).toBe(0.2)
    expect(merged.topP).toBe(0.8)
    expect(merged.maxTokens).toBe(1024)
  })

  it('builds the same complete agent update request shape used by the settings page', () => {
    const draft = buildAgentSettingsDraftFromAgent(
      makeAgent({
        description: 'A useful assistant',
        tools: [{ id: 'tool-1', name: 'Web Search' }],
        mcp_tools: [{ id: 'mcp-tool-1', name: 'Repo Search', server_id: 'server-1' }],
        skills: [{ id: 'skill-1', name: 'Research Skill' }],
        sub_agents: [{ id: 'sub-agent-1', name: 'Helper Agent', description: null }],
        required_link_ids: ['mcp-tool-1'],
        middleware_configs: [
          { type: 'human_in_the_loop', params: { interrupt_on: { web_search: true } } },
        ],
        model_params: { temperature: 0.4, top_p: 0.9, max_tokens: 2048 },
        opener_questions: ['Start here'],
        model_fallback_ids: ['model-fallback-a'],
        runtime_policy: {
          version: 1,
          filesystem: { mode: 'inspect' },
          todo: { enabled: false },
          summarization: { mode: 'preset', preset: 'balanced_context_v1' },
        },
      }),
    )

    expect(buildAgentUpdateRequest(draft)).toEqual({
      name: 'Research Agent',
      description: 'A useful assistant',
      system_prompt: 'You are a researcher.',
      model_id: 'model-primary',
      identity_mode: 'per_user',
      tool_ids: ['tool-1'],
      mcp_tool_ids: ['mcp-tool-1'],
      pinned_tool_ids: [],
      pinned_mcp_tool_ids: [],
      skill_ids: ['skill-1'],
      sub_agent_ids: ['sub-agent-1'],
      required_link_ids: ['mcp-tool-1'],
      middleware_configs: [
        { type: 'human_in_the_loop', params: { interrupt_on: { web_search: true } } },
      ],
      model_params: { temperature: 0.4, top_p: 0.9, max_tokens: 2048 },
      opener_questions: ['Start here'],
      model_fallback_ids: ['model-fallback-a'],
      runtime_policy: {
        version: 1,
        filesystem: { mode: 'inspect' },
        todo: { enabled: false },
        summarization: { mode: 'preset', preset: 'balanced_context_v1' },
      },
    })
  })

  it('sends back the stored middleware params when a save only renames the agent', () => {
    const agent = makeAgent({ middleware_configs: storedMiddlewareConfigs() })
    const draft = { ...buildAgentSettingsDraftFromAgent(agent), name: 'Renamed' }

    const request = buildAgentUpdateRequest(draft)

    expect(request.middleware_configs).toEqual(storedMiddlewareConfigs())
    expect(request.middleware_configs?.[0].params).not.toBe(agent.middleware_configs[0].params)
  })

  it('keeps every saved entry of a type the agent has more than once', () => {
    const configs = [
      { type: 'pii', params: { pii_type: 'email', strategy: 'block' } },
      { type: 'tool_retry', params: {} },
      { type: 'pii', params: { pii_type: 'credit_card', strategy: 'mask' } },
    ]
    const draft = {
      ...buildAgentSettingsDraftFromAgent(makeAgent({ middleware_configs: configs })),
      name: 'Renamed',
    }

    expect(buildAgentUpdateRequest(draft).middleware_configs).toEqual([
      { type: 'pii', params: { pii_type: 'email', strategy: 'block' } },
      { type: 'pii', params: { pii_type: 'credit_card', strategy: 'mask' } },
      { type: 'tool_retry', params: {} },
    ])
  })

  it('drops a middleware type the user removed', () => {
    const draft = buildAgentSettingsDraftFromAgent(
      makeAgent({ middleware_configs: storedMiddlewareConfigs() }),
    )

    const request = buildAgentUpdateRequest({
      ...draft,
      selectedMiddlewareTypes: new Set(['human_in_the_loop', 'tool_call_limit']),
    })

    expect(request.middleware_configs).toEqual([
      { type: 'human_in_the_loop', params: { interrupt_on: { web_search: true } } },
      { type: 'tool_call_limit', params: { run_limit: 20 } },
    ])
  })

  it('gives a newly added middleware type empty params', () => {
    const draft = buildAgentSettingsDraftFromAgent(
      makeAgent({ middleware_configs: storedMiddlewareConfigs() }),
    )

    const request = buildAgentUpdateRequest({
      ...draft,
      selectedMiddlewareTypes: new Set([...draft.selectedMiddlewareTypes, 'tool_retry']),
    })

    expect(request.middleware_configs).toEqual([
      ...storedMiddlewareConfigs(),
      { type: 'tool_retry', params: {} },
    ])
  })

  it('keeps stored model_params keys and replaces only the three the editors set', () => {
    const stored: ModelParams & { recursion_limit: number } = {
      temperature: 0.4,
      top_p: 0.9,
      max_tokens: 2048,
      recursion_limit: 50,
    }
    const draft = buildAgentSettingsDraftFromAgent(makeAgent({ model_params: stored }))

    const request = buildAgentUpdateRequest({ ...draft, temperature: 0.1, maxTokens: 512 })

    expect(request.model_params).toEqual({
      temperature: 0.1,
      top_p: 0.9,
      max_tokens: 512,
      recursion_limit: 50,
    })
  })

  it('treats a pure reload as clean and round-trips stored params, taking a refetch into untouched drafts', () => {
    const stored: ModelParams & { recursion_limit: number } = {
      temperature: 0.4,
      top_p: 0.9,
      max_tokens: 2048,
      recursion_limit: 50,
    }
    const agent = makeAgent({ middleware_configs: storedMiddlewareConfigs(), model_params: stored })
    const baseline = buildAgentSettingsDraftFromAgent(agent)
    const reloaded = buildAgentSettingsDraftFromAgent(agent)

    expect(isAgentSettingsDraftDirty(reloaded, baseline)).toBe(false)
    const request = buildAgentUpdateRequest(reloaded)
    expect(request.middleware_configs).toEqual(agent.middleware_configs)
    expect(request.model_params).toEqual(stored)

    const changedConfigs = storedMiddlewareConfigs()
    changedConfigs[1] = { type: 'model_call_limit', params: { run_limit: 9 } }
    const refetched = buildAgentSettingsDraftFromAgent(
      makeAgent({
        middleware_configs: changedConfigs,
        model_params: { ...stored, recursion_limit: 80 },
      }),
    )
    const merged = mergeUntouchedAgentSettingsDraft(
      { ...baseline, name: 'Renamed' },
      baseline,
      refetched,
    )

    expect(isAgentSettingsDraftDirty(baseline, refetched)).toBe(true)
    expect(isAgentSettingsDraftDirty({ ...merged, name: refetched.name }, refetched)).toBe(false)
    expect(buildAgentUpdateRequest(merged).middleware_configs).toEqual(changedConfigs)
    expect(buildAgentUpdateRequest(merged).model_params).toEqual({ ...stored, recursion_limit: 80 })
  })

  it('treats a changed required mark as dirty and keeps it across a refetch merge (S29)', () => {
    const agent = makeAgent({ tools: [{ id: 'tool-1', name: 'Web Search' }] })
    const baseline = buildAgentSettingsDraftFromAgent(agent)
    const draft = { ...baseline, requiredLinkIds: new Set(['tool-1']) }
    expect(isAgentSettingsDraftDirty(draft, baseline)).toBe(true)
    const next = buildAgentSettingsDraftFromAgent({ ...agent, name: 'Renamed' })
    const merged = mergeUntouchedAgentSettingsDraft(draft, baseline, next)
    expect(Array.from(merged.requiredLinkIds)).toEqual(['tool-1'])
    expect(buildAgentUpdateRequest(merged).required_link_ids).toEqual(['tool-1'])
  })

  it('sends emptied fields as empty values, because the server keeps whatever is missing or null', () => {
    const saved = buildAgentSettingsDraftFromAgent(
      makeAgent({ description: 'Old description', model_fallback_ids: ['model-fallback-a'] }),
    )

    const request = buildAgentUpdateRequest({ ...saved, description: '', fallbackIds: [] })

    expect(request).toMatchObject({ description: '', model_fallback_ids: [], runtime_policy: null })
  })

  it('preserves a stored false policy across draft reload, merge, and save', () => {
    const storedPolicy = {
      version: 1 as const,
      filesystem: { mode: 'artifact_write' as const },
      todo: { enabled: false },
      summarization: { mode: 'auto' as const },
    }
    const baseline = buildAgentSettingsDraftFromAgent(makeAgent({ runtime_policy: storedPolicy }))
    const refetched = buildAgentSettingsDraftFromAgent(makeAgent({ runtime_policy: storedPolicy }))
    const merged = mergeUntouchedAgentSettingsDraft(baseline, baseline, refetched)

    expect(merged.runtimePolicy).toEqual(storedPolicy)
    expect(merged.runtimePolicy).not.toBe(storedPolicy)
    expect(buildAgentUpdateRequest(merged).runtime_policy).toEqual(storedPolicy)
    expect(isAgentSettingsDraftDirty(merged, refetched)).toBe(false)
  })

  it('keeps a disconnected past-conversations policy through reload and save, and treats unset as connected', () => {
    const base = {
      version: 1 as const,
      filesystem: { mode: 'artifact_write' as const },
      todo: { enabled: true },
      summarization: { mode: 'auto' as const },
    }
    const disconnected = { ...base, reference: { past_conversations: false } }
    const stored = buildAgentSettingsDraftFromAgent(makeAgent({ runtime_policy: disconnected }))
    const plain = buildAgentSettingsDraftFromAgent(makeAgent({ runtime_policy: base }))

    expect(buildAgentUpdateRequest(stored).runtime_policy).toEqual(disconnected)
    expect(isAgentSettingsDraftDirty(stored, plain)).toBe(true)
    const connected = {
      ...plain,
      runtimePolicy: { ...base, reference: { past_conversations: true } },
    }
    expect(isAgentSettingsDraftDirty(connected, plain)).toBe(false)
  })

  it('keeps requests to other conversations through reload and save', () => {
    const base = {
      version: 1 as const,
      filesystem: { mode: 'artifact_write' as const },
      todo: { enabled: true },
      summarization: { mode: 'auto' as const },
    }
    const sending = { ...base, reference: { conversation_messages: true } }
    const stored = buildAgentSettingsDraftFromAgent(makeAgent({ runtime_policy: sending }))
    const plain = buildAgentSettingsDraftFromAgent(makeAgent({ runtime_policy: base }))

    expect(buildAgentUpdateRequest(stored).runtime_policy).toEqual(sending)
    expect(isAgentSettingsDraftDirty(stored, plain)).toBe(true)
    const unset = {
      ...plain,
      runtimePolicy: { ...base, reference: { conversation_messages: false } },
    }
    expect(isAgentSettingsDraftDirty(unset, plain)).toBe(false)
  })

  it('keeps goals turned off through reload and save, and treats unset as allowed', () => {
    const base = {
      version: 1 as const,
      filesystem: { mode: 'artifact_write' as const },
      todo: { enabled: true },
      summarization: { mode: 'auto' as const },
    }
    const off = { ...base, goals: { enabled: false } }
    const stored = buildAgentSettingsDraftFromAgent(makeAgent({ runtime_policy: off }))
    const plain = buildAgentSettingsDraftFromAgent(makeAgent({ runtime_policy: base }))

    expect(buildAgentUpdateRequest(stored).runtime_policy).toEqual(off)
    expect(isAgentSettingsDraftDirty(stored, plain)).toBe(true)
    const allowed = { ...plain, runtimePolicy: { ...base, goals: { enabled: true } } }
    expect(isAgentSettingsDraftDirty(allowed, plain)).toBe(false)
  })

  it('keeps background subagents through reload and save, whatever their order', () => {
    const base = {
      version: 1 as const,
      filesystem: { mode: 'artifact_write' as const },
      todo: { enabled: true },
      summarization: { mode: 'auto' as const },
    }
    const first = { notify_parent: true, update_strategy: 'enqueue' as const }
    const second = { notify_parent: false, update_strategy: 'interrupt' as const }
    const policy = { ...base, async_subagents: { agents: { 'sub-a': first, 'sub-b': second } } }
    const stored = buildAgentSettingsDraftFromAgent(makeAgent({ runtime_policy: policy }))
    const plain = buildAgentSettingsDraftFromAgent(makeAgent({ runtime_policy: base }))

    const saved = buildAgentUpdateRequest(stored).runtime_policy
    expect(saved).toEqual(policy)
    expect(saved?.async_subagents).not.toBe(policy.async_subagents)
    expect(isAgentSettingsDraftDirty(stored, plain)).toBe(true)

    const reordered = {
      ...stored,
      runtimePolicy: { ...base, async_subagents: { agents: { 'sub-b': second, 'sub-a': first } } },
    }
    expect(isAgentSettingsDraftDirty(reordered, stored)).toBe(false)
    const changed = {
      ...stored,
      runtimePolicy: {
        ...base,
        async_subagents: {
          agents: { 'sub-a': first, 'sub-b': { ...second, notify_parent: true } },
        },
      },
    }
    expect(isAgentSettingsDraftDirty(changed, stored)).toBe(true)

    const empty = { ...plain, runtimePolicy: { ...base, async_subagents: { agents: {} } } }
    expect(isAgentSettingsDraftDirty(empty, plain)).toBe(false)
    expect(buildAgentUpdateRequest(empty).runtime_policy).toEqual(base)
  })

  it('keeps a locally changed runtime policy when a refetch merges untouched fields', () => {
    const baseline = buildAgentSettingsDraftFromAgent(makeAgent({ runtime_policy: null }))
    const localPolicy = {
      version: 1 as const,
      filesystem: { mode: 'inspect' as const },
      todo: { enabled: false },
      summarization: { mode: 'auto' as const },
    }
    const refetched = buildAgentSettingsDraftFromAgent(
      makeAgent({ name: 'Refetched name', runtime_policy: null }),
    )
    const merged = mergeUntouchedAgentSettingsDraft(
      { ...baseline, runtimePolicy: localPolicy },
      baseline,
      refetched,
    )

    expect(merged.name).toBe('Refetched name')
    expect(merged.runtimePolicy).toEqual(localPolicy)
    expect(isAgentSettingsDraftDirty(merged, refetched)).toBe(true)
  })

  it('serializes the recommended null runtime policy from manual creation', () => {
    const manualRequest = buildAgentCreateRequest({
      name: 'Manual Agent',
      description: 'Manual description',
      systemPrompt: 'Be helpful.',
      modelId: 'model-1',
      identityMode: 'per_user',
      toolIds: ['tool-1'],
      mcpToolIds: [],
      skillIds: [],
      subAgentIds: [],
      middlewareTypes: [],
      temperature: 0.7,
      topP: 1,
      maxTokens: 4096,
      openerQuestions: [],
      runtimePolicy: null,
    })
    expect(manualRequest).toHaveProperty('runtime_policy', null)
    expect(manualRequest.opener_questions).toEqual([])
  })

  it('serializes a custom false and balanced runtime policy identically for form and visual creation', () => {
    const runtimePolicy = {
      version: 1 as const,
      filesystem: { mode: 'inspect' as const },
      todo: { enabled: false },
      summarization: { mode: 'preset' as const, preset: 'balanced_context_v1' as const },
    }
    const formRequest = buildAgentCreateRequest({
      name: 'Manual Agent',
      description: 'Manual description',
      systemPrompt: 'Be helpful.',
      modelId: 'model-1',
      identityMode: 'per_user',
      toolIds: ['tool-1'],
      mcpToolIds: [],
      skillIds: [],
      subAgentIds: [],
      middlewareTypes: [],
      temperature: 0.7,
      topP: 1,
      maxTokens: 4096,
      openerQuestions: [],
      runtimePolicy,
    })
    const visualRequest = buildAgentCreateRequest({
      name: 'Visual Agent',
      description: '',
      systemPrompt: '',
      modelId: 'model-1',
      identityMode: 'per_user',
      toolIds: [],
      mcpToolIds: [],
      skillIds: [],
      subAgentIds: [],
      middlewareTypes: [],
      temperature: 0.7,
      topP: 1,
      maxTokens: 4096,
      runtimePolicy,
    })

    expect(formRequest.runtime_policy).toEqual(runtimePolicy)
    expect(visualRequest.runtime_policy).toEqual(runtimePolicy)
    expect(visualRequest).not.toHaveProperty('opener_questions')
    expect(visualRequest.name).toBe('Visual Agent')
  })

  it('keeps the runtime policy omitted for legacy create callers', () => {
    const request = buildAgentCreateRequest({
      name: 'Legacy Agent',
      systemPrompt: '',
      modelId: 'model-1',
      identityMode: 'per_user',
      toolIds: [],
      mcpToolIds: [],
      skillIds: [],
      subAgentIds: [],
      middlewareTypes: [],
      temperature: 0.7,
      topP: 1,
      maxTokens: 4096,
    })

    expect(request).not.toHaveProperty('runtime_policy')
  })

  it('creates new agents with empty middleware params and only the three model params', () => {
    const request = buildAgentCreateRequest({
      name: 'New Agent',
      systemPrompt: '',
      modelId: 'model-1',
      identityMode: 'per_user',
      toolIds: [],
      mcpToolIds: [],
      skillIds: [],
      subAgentIds: [],
      middlewareTypes: ['human_in_the_loop'],
      temperature: 0.7,
      topP: 1,
      maxTokens: 4096,
    })

    expect(request.middleware_configs).toEqual([{ type: 'human_in_the_loop', params: {} }])
    expect(request.model_params).toEqual({ temperature: 0.7, top_p: 1, max_tokens: 4096 })
  })

  it('rejects a balanced runtime policy without a usable selected-model context window', () => {
    const balancedPolicy = {
      version: 1 as const,
      filesystem: { mode: 'artifact_write' as const },
      todo: { enabled: false },
      summarization: { mode: 'preset' as const, preset: 'balanced_context_v1' as const },
    }

    expect(isRuntimePolicyCompatibleWithContextWindow(balancedPolicy, null)).toBe(false)
    expect(isRuntimePolicyCompatibleWithContextWindow(balancedPolicy, 0)).toBe(false)
    expect(isRuntimePolicyCompatibleWithContextWindow(balancedPolicy, 128_000)).toBe(true)
    expect(
      isRuntimePolicyCompatibleWithContextWindow(
        { ...balancedPolicy, summarization: { mode: 'auto' } },
        null,
      ),
    ).toBe(true)
    expect(isRuntimePolicyCompatibleWithContextWindow(null, null)).toBe(true)
  })

  it('leaves each creation surface responsible for its existing whitespace normalization', () => {
    const manualRequest = buildAgentCreateRequest({
      name: 'Manual Agent',
      description: undefined,
      systemPrompt: '',
      modelId: 'model-1',
      identityMode: 'per_user',
      toolIds: [],
      mcpToolIds: [],
      skillIds: [],
      subAgentIds: [],
      middlewareTypes: [],
      temperature: 0.7,
      topP: 1,
      maxTokens: 4096,
    })
    const visualRequest = buildAgentCreateRequest({
      name: '  Visual Agent  ',
      description: '  visual description  ',
      systemPrompt: '',
      modelId: 'model-1',
      identityMode: 'per_user',
      toolIds: [],
      mcpToolIds: [],
      skillIds: [],
      subAgentIds: [],
      middlewareTypes: [],
      temperature: 0.7,
      topP: 1,
      maxTokens: 4096,
    })

    expect(manualRequest.description).toBeUndefined()
    expect(visualRequest.name).toBe('  Visual Agent  ')
    expect(visualRequest.description).toBe('  visual description  ')
  })
})

it('saves explicit High, can turn it off and preserves unrelated stored parameters', () => {
  const baseline = buildAgentSettingsDraftFromAgent(makeAgent())
  const high = { ...baseline, highReasoning: true }
  expect(isAgentSettingsDraftDirty(high, baseline)).toBe(true)
  expect(buildAgentUpdateRequest(high).model_params).toMatchObject({ reasoning_effort: 'high' })
  const reloaded = buildAgentSettingsDraftFromAgent(
    makeAgent({
      model_params: {
        max_tokens: 16000,
        reasoning_effort: 'high',
      },
    }),
  )
  expect(reloaded.highReasoning).toBe(true)
  expect(buildAgentUpdateRequest({ ...reloaded, highReasoning: false }).model_params).toEqual({
    max_tokens: 16000,
    temperature: DEFAULT_TEMPERATURE,
    top_p: DEFAULT_TOP_P,
  })
  const custom = buildAgentSettingsDraftFromAgent(
    makeAgent({ model_params: { reasoning_effort: 'medium' } }),
  )
  expect(buildAgentUpdateRequest({ ...custom, name: '보존' }).model_params?.reasoning_effort).toBe(
    'medium',
  )
})

describe('savedSettingsVersion', () => {
  const tools = [
    { id: 'tool-1', name: 'Web Search' },
    { id: 'tool-2', name: 'Calculator' },
  ]
  const saved = makeAgent({
    tools,
    skills: [{ id: 'skill-1', name: 'Report', slug: 'report', kind: 'text', description: null }],
    model_fallback_ids: ['model-a', 'model-b'],
    model_params: { temperature: 0.3 },
    opener_questions: ['What should I research?'],
  })

  it.each<[string, Partial<Agent>]>([
    [
      'a new profile image',
      {
        updated_at: '2026-01-01T00:00:05Z',
        image_url: '/api/agents/agent-1/image?t=5',
        image_source: '3d',
        image_appearance_version: 1,
        image_capture_version: 1,
      },
    ],
    ['use of the agent', { unread_count: 3, last_used_at: '2026-01-02T00:00:00Z' }],
    ['the same tools in another order', { tools: [...tools].reverse() }],
  ])('stays the same after %s', (_change, change) => {
    expect(savedSettingsVersion({ ...saved, ...change })).toBe(savedSettingsVersion(saved))
  })

  it.each<[string, Partial<Agent>]>([
    ['name', { name: 'Research Agent 2' }],
    ['instructions', { system_prompt: 'You are a researcher. 😁' }],
    ['model', { model: { id: 'model-b', display_name: 'GPT-4o' } }],
    ['model connection', { llm_credential_id: 'credential-1' }],
    ['order of the fallback models', { model_fallback_ids: ['model-b', 'model-a'] }],
    ['model parameters', { model_params: { temperature: 0.4 } }],
    ['tools', { tools: tools.slice(1) }],
    ['skills', { skills: [] }],
    ['middleware', { middleware_configs: storedMiddlewareConfigs() }],
    ['opener questions', { opener_questions: ['What should I write?'] }],
    ['runtime policy', { runtime_policy: saved.runtime_policy_effective }],
  ])('changes with the %s', (_setting, change) => {
    const before = { ...saved, system_prompt: 'You are a researcher. 😀' }
    expect(savedSettingsVersion({ ...before, ...change })).not.toBe(savedSettingsVersion(before))
  })
})

it('새 에이전트에 도구를 연결해도 직접 고정하기 전에는 항상 표시하지 않는다', () => {
  const draft = createEmptyAgentSettingsDraft()
  draft.selectedToolIds.add('weather')
  draft.selectedMcpToolIds.add('city')
  expect(buildAgentUpdateRequest(draft)).toMatchObject({
    pinned_tool_ids: [],
    pinned_mcp_tool_ids: [],
  })
})

it('도구 고정 상태를 읽고 연결을 해제한 도구의 고정은 저장하지 않는다', () => {
  const baseline = buildAgentSettingsDraftFromAgent(
    makeAgent({
      tools: [{ id: 'weather', name: '일기 예보', pinned: true }],
      mcp_tools: [{ id: 'city', name: '도시 검색', server_id: 'local', pinned: true }],
    }),
  )
  expect(buildAgentUpdateRequest(baseline)).toMatchObject({
    pinned_tool_ids: ['weather'],
    pinned_mcp_tool_ids: ['city'],
  })
  const unpinned = { ...baseline, pinnedToolIds: new Set<string>() }
  expect(isAgentSettingsDraftDirty(unpinned, baseline)).toBe(true)
  const detached = { ...unpinned, selectedMcpToolIds: new Set<string>() }
  expect(buildAgentUpdateRequest(detached)).toMatchObject({
    pinned_tool_ids: [],
    pinned_mcp_tool_ids: [],
  })
  expect(settingsAfterSaving(detached).pinnedMcpToolIds.size).toBe(0)
})
