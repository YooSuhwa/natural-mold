import { useEffect, useMemo, useReducer } from 'react'
import type { Agent, AgentIdentityMode, AgentUpdateRequest, RuntimePolicyV1 } from '@/lib/types'
import { toggleSetItem } from '@/lib/utils'
import {
  buildAgentSettingsDraftFromAgent,
  buildAgentUpdateRequest,
  CONNECTION_FIELDS,
  createEmptyAgentSettingsDraft,
  DEFAULT_MAX_TOKENS,
  DEFAULT_TEMPERATURE,
  DEFAULT_TOP_P,
  fieldsChangedElsewhere,
  isAgentSettingsDraftDirty,
  mergeUntouchedAgentSettingsDraft,
  rebaseAgentUpdate,
  sameField,
  settingsAfterSaving,
  type AgentSettingsDraft,
  type AgentSettingsField,
} from '../_lib/agent-settings-draft'

type DraftState = {
  draft: AgentSettingsDraft
  baseline: AgentSettingsDraft | null
  agentId: string | null
  sent: readonly AgentSettingsDraft[]
  overlaps: readonly AgentSettingsField[]
}

type DraftAction =
  | { type: 'syncAgent'; agent: Agent }
  | { type: 'send' }
  | { type: 'doubtConnections' }
  | { type: 'setName'; value: string }
  | { type: 'setDescription'; value: string }
  | { type: 'setSystemPrompt'; value: string }
  | { type: 'setModelId'; value: string }
  | { type: 'setIdentityMode'; value: AgentIdentityMode }
  | { type: 'setFallbackIds'; value: string[] }
  | { type: 'toggleTool'; id: string }
  | { type: 'toggleMcpTool'; id: string }
  | { type: 'toggleSkill'; id: string }
  | { type: 'toggleSubAgent'; id: string }
  | { type: 'toggleRequired'; id: string }
  | { type: 'setTemperature'; value: number }
  | { type: 'setTopP'; value: number }
  | { type: 'setMaxTokens'; value: number }
  | { type: 'setHighReasoning'; value: boolean }
  | { type: 'resetModelParams' }
  | { type: 'toggleMiddleware'; middlewareType: string }
  | { type: 'setOpenerQuestions'; value: string[] }
  | { type: 'setRuntimePolicy'; value: RuntimePolicyV1 | null }

export type AgentSettingsDraftActions = {
  setName: (value: string) => void
  setDescription: (value: string) => void
  setSystemPrompt: (value: string) => void
  setModelId: (value: string) => void
  setIdentityMode: (value: AgentIdentityMode) => void
  setFallbackIds: (value: string[]) => void
  toggleTool: (id: string) => void
  toggleMcpTool: (id: string) => void
  toggleSkill: (id: string) => void
  toggleSubAgent: (id: string) => void
  toggleRequired: (id: string) => void
  setTemperature: (value: number) => void
  setTopP: (value: number) => void
  setMaxTokens: (value: number) => void
  setHighReasoning: (value: boolean) => void
  resetModelParams: () => void
  toggleMiddleware: (middlewareType: string) => void
  setOpenerQuestions: (value: string[]) => void
  setRuntimePolicy: (value: RuntimePolicyV1 | null) => void
}

const INITIAL_STATE: DraftState = {
  draft: createEmptyAgentSettingsDraft(),
  baseline: null,
  agentId: null,
  sent: [],
  overlaps: [],
}

function agentSettingsDraftReducer(state: DraftState, action: DraftAction): DraftState {
  const next = applyDraftAction(state, action)
  const { draft, baseline } = next
  const overlaps = next.overlaps.filter((field) => baseline && !sameField(field, draft, baseline))
  return { ...next, overlaps }
}

function applyDraftAction(state: DraftState, action: DraftAction): DraftState {
  switch (action.type) {
    case 'syncAgent': {
      const nextBaseline = buildAgentSettingsDraftFromAgent(action.agent)
      if (!state.baseline || state.agentId !== action.agent.id) {
        return {
          draft: nextBaseline,
          baseline: nextBaseline,
          agentId: action.agent.id,
          sent: [],
          overlaps: [],
        }
      }
      const changed = fieldsChangedElsewhere(state.baseline, nextBaseline, state.sent)
      return {
        draft: mergeUntouchedAgentSettingsDraft(state.draft, state.baseline, nextBaseline),
        baseline: nextBaseline,
        agentId: action.agent.id,
        sent: isAgentSettingsDraftDirty(nextBaseline, state.baseline) ? [] : state.sent,
        overlaps: [...new Set([...state.overlaps, ...changed])],
      }
    }
    case 'send':
      return { ...state, sent: [...state.sent, settingsAfterSaving(state.draft)], overlaps: [] }
    case 'doubtConnections':
      return { ...state, overlaps: [...new Set([...state.overlaps, ...CONNECTION_FIELDS])] }
    case 'setName':
      return { ...state, draft: { ...state.draft, name: action.value } }
    case 'setDescription':
      return { ...state, draft: { ...state.draft, description: action.value } }
    case 'setSystemPrompt':
      return { ...state, draft: { ...state.draft, systemPrompt: action.value } }
    case 'setModelId':
      return { ...state, draft: { ...state.draft, modelId: action.value } }
    case 'setIdentityMode':
      return { ...state, draft: { ...state.draft, identityMode: action.value } }
    case 'setFallbackIds':
      return { ...state, draft: { ...state.draft, fallbackIds: [...action.value] } }
    case 'toggleTool':
      return {
        ...state,
        draft: {
          ...state.draft,
          selectedToolIds: toggleSetItem(state.draft.selectedToolIds, action.id),
        },
      }
    case 'toggleMcpTool':
      return {
        ...state,
        draft: {
          ...state.draft,
          selectedMcpToolIds: toggleSetItem(state.draft.selectedMcpToolIds, action.id),
        },
      }
    case 'toggleSkill':
      return {
        ...state,
        draft: {
          ...state.draft,
          selectedSkillIds: toggleSetItem(state.draft.selectedSkillIds, action.id),
        },
      }
    case 'toggleSubAgent':
      return {
        ...state,
        draft: {
          ...state.draft,
          selectedSubAgentIds: toggleSetItem(state.draft.selectedSubAgentIds, action.id),
        },
      }
    case 'toggleRequired':
      return {
        ...state,
        draft: {
          ...state.draft,
          requiredLinkIds: toggleSetItem(state.draft.requiredLinkIds, action.id),
        },
      }
    case 'setTemperature':
      return { ...state, draft: { ...state.draft, temperature: action.value } }
    case 'setTopP':
      return { ...state, draft: { ...state.draft, topP: action.value } }
    case 'setMaxTokens':
      return { ...state, draft: { ...state.draft, maxTokens: action.value } }
    case 'setHighReasoning':
      return { ...state, draft: { ...state.draft, highReasoning: action.value } }
    case 'resetModelParams':
      return {
        ...state,
        draft: {
          ...state.draft,
          temperature: DEFAULT_TEMPERATURE,
          topP: DEFAULT_TOP_P,
          maxTokens: DEFAULT_MAX_TOKENS,
          highReasoning: false,
        },
      }
    case 'toggleMiddleware':
      return {
        ...state,
        draft: {
          ...state.draft,
          selectedMiddlewareTypes: toggleSetItem(
            state.draft.selectedMiddlewareTypes,
            action.middlewareType,
          ),
        },
      }
    case 'setOpenerQuestions':
      return { ...state, draft: { ...state.draft, openerQuestions: [...action.value] } }
    case 'setRuntimePolicy':
      return { ...state, draft: { ...state.draft, runtimePolicy: action.value } }
  }
}

export function useAgentSettingsDraft(agent: Agent | undefined) {
  const [state, dispatch] = useReducer(agentSettingsDraftReducer, INITIAL_STATE)

  useEffect(() => {
    if (!agent) return
    dispatch({ type: 'syncAgent', agent })
  }, [agent])

  const actions = useMemo<AgentSettingsDraftActions>(
    () => ({
      setName: (value) => dispatch({ type: 'setName', value }),
      setDescription: (value) => dispatch({ type: 'setDescription', value }),
      setSystemPrompt: (value) => dispatch({ type: 'setSystemPrompt', value }),
      setModelId: (value) => dispatch({ type: 'setModelId', value }),
      setIdentityMode: (value) => dispatch({ type: 'setIdentityMode', value }),
      setFallbackIds: (value) => dispatch({ type: 'setFallbackIds', value }),
      toggleTool: (id) => dispatch({ type: 'toggleTool', id }),
      toggleMcpTool: (id) => dispatch({ type: 'toggleMcpTool', id }),
      toggleSkill: (id) => dispatch({ type: 'toggleSkill', id }),
      toggleSubAgent: (id) => dispatch({ type: 'toggleSubAgent', id }),
      toggleRequired: (id) => dispatch({ type: 'toggleRequired', id }),
      setTemperature: (value) => dispatch({ type: 'setTemperature', value }),
      setTopP: (value) => dispatch({ type: 'setTopP', value }),
      setMaxTokens: (value) => dispatch({ type: 'setMaxTokens', value }),
      setHighReasoning: (value) => dispatch({ type: 'setHighReasoning', value }),
      resetModelParams: () => dispatch({ type: 'resetModelParams' }),
      toggleMiddleware: (middlewareType) => dispatch({ type: 'toggleMiddleware', middlewareType }),
      setOpenerQuestions: (value) => dispatch({ type: 'setOpenerQuestions', value }),
      setRuntimePolicy: (value) => dispatch({ type: 'setRuntimePolicy', value }),
    }),
    [],
  )

  const isDirty = useMemo(
    () => isAgentSettingsDraftDirty(state.draft, state.baseline),
    [state.draft, state.baseline],
  )
  const updateRequest = useMemo(() => buildAgentUpdateRequest(state.draft), [state.draft])

  function rebase(latest: Agent): AgentUpdateRequest | null {
    const { draft, baseline, sent } = state
    const changes = baseline && rebaseAgentUpdate(draft, baseline, sent, latest)
    if (!changes && latest.my_permissions) dispatch({ type: 'doubtConnections' })
    return changes
  }

  return {
    draft: state.draft,
    actions,
    isDirty,
    updateRequest,
    overlaps: state.overlaps,
    markSent: () => dispatch({ type: 'send' }),
    rebase,
  }
}
