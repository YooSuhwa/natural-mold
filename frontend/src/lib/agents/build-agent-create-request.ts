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
  openerQuestions?: string[]
  /**
   * `undefined` keeps legacy create callers byte-for-byte compatible;
   * `null` explicitly asks the server for its recommended policy.
   */
  runtimePolicy?: RuntimePolicyV1 | null
  /**
   * The saved agent an edit writes back to. Its middleware params and the
   * model params the editors do not show are sent back unchanged. Create
   * callers leave it out.
   */
  saved?: Pick<Agent, 'middleware_configs' | 'model_params'>
}

/**
 * The entries for the selected middleware types. A type the agent already has
 * keeps every saved entry of it with its params (the editors only choose types,
 * so they cannot show them; a type may be saved more than once, such as one PII
 * entry per kind), a newly selected type starts with one entry without params,
 * and an unselected type is dropped.
 */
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

/** The saved model params with the three the editors set replaced; other keys are kept. */
export function buildModelParams(
  values: { temperature: number; topP: number; maxTokens: number },
  saved: ModelParams | null | undefined,
): ModelParams {
  return {
    ...structuredClone(saved ?? {}),
    temperature: values.temperature,
    top_p: values.topP,
    max_tokens: values.maxTokens,
  }
}

/**
 * Build the existing agent-create request used by manual and visual creation.
 *
 * Untouched legacy callers omit `runtime_policy`. The manual-create advanced
 * control passes either an explicit recommended `null` or a complete policy.
 */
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
