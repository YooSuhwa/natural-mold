import type {
  Agent,
  AgentCreateRequest,
  AgentIdentityMode,
  MiddlewareConfigEntry,
  ModelParams,
  RuntimePolicyV1,
} from '@/lib/types'

type AgentCreateRequestInput = {
  name: string
  description?: string
  systemPrompt: string
  modelId: string
  identityMode: AgentIdentityMode
  toolIds: Iterable<string>
  mcpToolIds: Iterable<string>
  skillIds: Iterable<string>
  subAgentIds: Iterable<string>
  middlewareTypes: Iterable<string>
  temperature: number
  topP: number
  maxTokens: number
  highReasoning?: boolean
  openerQuestions?: string[]
  runtimePolicy?: RuntimePolicyV1 | null
  saved?: Pick<Agent, 'middleware_configs' | 'model_params'>
}

export function buildMiddlewareConfigs(
  types: Iterable<string>,
  savedConfigs: readonly MiddlewareConfigEntry[] | null | undefined,
): MiddlewareConfigEntry[] {
  return Array.from(types).flatMap((type) => {
    const saved = (savedConfigs ?? []).filter((config) => config.type === type)
    if (saved.length === 0) return [{ type, params: {} }]
    return saved.map((config) => ({ type, params: structuredClone(config.params ?? {}) }))
  })
}

export function buildModelParams(
  values: { temperature: number; topP: number; maxTokens: number; highReasoning?: boolean },
  saved: ModelParams | null | undefined,
): ModelParams {
  const params = structuredClone(saved ?? {})
  if (values.highReasoning) params.reasoning_effort = 'high'
  else if (values.highReasoning === false && params.reasoning_effort === 'high')
    delete params.reasoning_effort
  return {
    ...params,
    temperature: values.temperature,
    top_p: values.topP,
    max_tokens: values.maxTokens,
  }
}

export function buildAgentCreateRequest(input: AgentCreateRequestInput): AgentCreateRequest {
  const request: AgentCreateRequest = {
    name: input.name,
    description: input.description,
    system_prompt: input.systemPrompt,
    model_id: input.modelId,
    identity_mode: input.identityMode,
    tool_ids: Array.from(input.toolIds),
    mcp_tool_ids: Array.from(input.mcpToolIds),
    skill_ids: Array.from(input.skillIds),
    sub_agent_ids: Array.from(input.subAgentIds),
    middleware_configs: buildMiddlewareConfigs(
      input.middlewareTypes,
      input.saved?.middleware_configs,
    ),
    model_params: buildModelParams(input, input.saved?.model_params),
  }
  if (input.openerQuestions !== undefined) {
    request.opener_questions = input.openerQuestions
  }
  if (input.runtimePolicy !== undefined) {
    request.runtime_policy = input.runtimePolicy
  }
  return request
}
