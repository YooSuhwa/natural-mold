import { useEffect, useMemo, useReducer } from 'react'
import { SaveRefusedError } from '@/lib/agents/save-refused-error'
import { isTemporaryError } from '@/lib/api/client'
import { DelegationDeclinedError } from '@/lib/sharing/delegation-confirm-request'
import type { Agent, AgentIdentityMode, RuntimePolicyV1 } from '@/lib/types'
import { toggleSetItem } from '@/lib/utils'
import {
  buildAgentSettingsDraftFromAgent,
  buildAgentUpdateRequest,
  CONNECTION_FIELDS,
  createEmptyAgentSettingsDraft,
  DEFAULT_MAX_TOKENS,
  DEFAULT_TEMPERATURE,
  DEFAULT_TOP_P,
  editedFields,
  fieldsChangedElsewhere,
  finishEditing,
  isAgentSettingsDraftDirty,
  linkedIds,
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
  readAt: string
  saving: boolean
  sent: readonly AgentSettingsDraft[]
  overlaps: readonly AgentSettingsField[]
  connectionsUnsure: boolean
}

type DraftAction =
  | { type: 'syncAgent'; agent: Agent }
  | { type: 'adoptModel'; agent: Agent }
  | { type: 'send' }
  | { type: 'refused'; shared: boolean }
  | { type: 'saved'; agent: Agent }
  | { type: 'failed'; mayBeSaved: boolean }
  | {
      type: 'finishEditing'
      edited: Partial<AgentSettingsDraft>
      opened: Partial<AgentSettingsDraft>
    }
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
  | { type: 'togglePin'; kind: 'tool' | 'mcp'; id: string }
  | { type: 'setTemperature'; value: number }
  | { type: 'setTopP'; value: number }
  | { type: 'setMaxTokens'; value: number }
  | { type: 'setHighReasoning'; value: boolean }
  | { type: 'resetModelParams' }
  | { type: 'toggleMiddleware'; middlewareType: string }
  | { type: 'setOpenerQuestions'; value: string[] }
  | { type: 'setRuntimePolicy'; value: RuntimePolicyV1 | null }

export type AgentSettingsDraftActions = {
  finishEditing: (edited: Partial<AgentSettingsDraft>, opened: Partial<AgentSettingsDraft>) => void
  setName: (value: string) => void
  setDescription: (value: string) => void
  setSystemPrompt: (value: string) => void
  setModelId: (value: string) => void
  adoptModel: (agent: Agent) => void
  setIdentityMode: (value: AgentIdentityMode) => void
  setFallbackIds: (value: string[]) => void
  toggleTool: (id: string) => void
  toggleMcpTool: (id: string) => void
  toggleSkill: (id: string) => void
  toggleSubAgent: (id: string) => void
  toggleRequired: (id: string) => void
  togglePin: (kind: 'tool' | 'mcp', id: string) => void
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
  readAt: '',
  saving: false,
  sent: [],
  overlaps: [],
  connectionsUnsure: false,
}

function syncAgent(state: DraftState, agent: Agent): DraftState {
  const nextBaseline = buildAgentSettingsDraftFromAgent(agent)
  if (!state.baseline || state.agentId !== agent.id) {
    return {
      ...INITIAL_STATE,
      draft: nextBaseline,
      baseline: nextBaseline,
      agentId: agent.id,
      readAt: agent.updated_at,
    }
  }
  const { draft, baseline, saving, sent, overlaps } = state
  const edited = editedFields(draft, baseline, sent)
  const changedElsewhere = fieldsChangedElsewhere(baseline, nextBaseline, sent)
  return {
    ...state,
    draft: mergeUntouchedAgentSettingsDraft(draft, baseline, nextBaseline, sent),
    baseline: nextBaseline,
    readAt: agent.updated_at,
    sent: isAgentSettingsDraftDirty(nextBaseline, baseline)
      ? stillRunning(saving, sent, baseline, nextBaseline)
      : sent,
    overlaps: [
      ...overlaps.filter((field) => sameField(field, nextBaseline, baseline)),
      ...changedElsewhere.filter((field) => edited.includes(field)),
    ],
  }
}

function stillRunning(
  saving: boolean,
  sent: readonly AgentSettingsDraft[],
  baseline: AgentSettingsDraft,
  nextBaseline: AgentSettingsDraft,
) {
  if (!saving) return []
  return sent
    .slice(-1)
    .map((running) =>
      mergeUntouchedAgentSettingsDraft(running, baseline, nextBaseline, sent.slice(0, -1)),
    )
}

function agentSettingsDraftReducer(state: DraftState, action: DraftAction): DraftState {
  switch (action.type) {
    case 'syncAgent':
      return syncAgent(state, action.agent)
    case 'adoptModel': {
      const readLater = state.agentId === action.agent.id && state.readAt > action.agent.updated_at
      const synced = readLater ? state : syncAgent(state, action.agent)
      const { modelId, highReasoning } =
        synced.baseline ?? buildAgentSettingsDraftFromAgent(action.agent)
      return {
        ...synced,
        draft: { ...synced.draft, modelId, highReasoning },
        overlaps: synced.overlaps.filter(
          (field) => field !== 'modelId' && field !== 'highReasoning',
        ),
      }
    }
    case 'finishEditing': {
      const { draft, changedMeanwhile } = finishEditing(state.draft, action.edited, action.opened)
      return { ...state, draft, overlaps: [...new Set([...state.overlaps, ...changedMeanwhile])] }
    }
    case 'send':
      return {
        ...state,
        saving: true,
        sent: [...state.sent, settingsAfterSaving(state.draft)],
        overlaps: [],
        connectionsUnsure: false,
      }
    case 'refused':
      return {
        ...state,
        saving: false,
        sent: state.sent.slice(0, -1),
        connectionsUnsure: action.shared,
      }
    case 'saved': {
      if (state.agentId !== action.agent.id) return state
      const readLater = state.readAt > action.agent.updated_at
      return { ...(readLater ? state : syncAgent(state, action.agent)), saving: false, sent: [] }
    }
    case 'failed':
      if (!state.saving) return state
      return {
        ...state,
        saving: false,
        sent: action.mayBeSaved ? state.sent : state.sent.slice(0, -1),
      }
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
    case 'togglePin': {
      const field = action.kind === 'tool' ? 'pinnedToolIds' : 'pinnedMcpToolIds'
      return {
        ...state,
        draft: { ...state.draft, [field]: toggleSetItem(state.draft[field], action.id) },
      }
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
      finishEditing: (edited, opened) => dispatch({ type: 'finishEditing', edited, opened }),
      setName: (value) => dispatch({ type: 'setName', value }),
      setDescription: (value) => dispatch({ type: 'setDescription', value }),
      setSystemPrompt: (value) => dispatch({ type: 'setSystemPrompt', value }),
      setModelId: (value) => dispatch({ type: 'setModelId', value }),
      adoptModel: (saved) => dispatch({ type: 'adoptModel', agent: saved }),
      setIdentityMode: (value) => dispatch({ type: 'setIdentityMode', value }),
      setFallbackIds: (value) => dispatch({ type: 'setFallbackIds', value }),
      toggleTool: (id) => dispatch({ type: 'toggleTool', id }),
      toggleMcpTool: (id) => dispatch({ type: 'toggleMcpTool', id }),
      toggleSkill: (id) => dispatch({ type: 'toggleSkill', id }),
      toggleSubAgent: (id) => dispatch({ type: 'toggleSubAgent', id }),
      toggleRequired: (id) => dispatch({ type: 'toggleRequired', id }),
      togglePin: (kind, id) => dispatch({ type: 'togglePin', kind, id }),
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
    () =>
      state.baseline !== null && editedFields(state.draft, state.baseline, state.sent).length > 0,
    [state.draft, state.baseline, state.sent],
  )
  const updateRequest = useMemo(
    () => ({
      ...buildAgentUpdateRequest(state.draft),
      ...(state.baseline && { shown_link_ids: linkedIds(state.baseline) }),
    }),
    [state.draft, state.baseline],
  )

  function rebase(latest: Agent) {
    const { draft, baseline, sent } = state
    const rebased = baseline && rebaseAgentUpdate(draft, baseline, sent, latest)
    if (!rebased || rebased instanceof Error)
      dispatch({ type: 'refused', shared: latest.my_permissions !== undefined })
    return rebased
  }

  const isUnsaved = (field: AgentSettingsField) =>
    state.baseline !== null && !sameField(field, state.draft, state.baseline)
  const overlaps = state.overlaps.filter(isUnsaved)
  const unsure = state.connectionsUnsure
    ? CONNECTION_FIELDS.filter((field) => isUnsaved(field) && !overlaps.includes(field))
    : []

  return {
    draft: state.draft,
    actions,
    isDirty,
    updateRequest,
    overlaps,
    unsure,
    markSent: () => dispatch({ type: 'send' }),
    markSaved: (saved: Agent) => dispatch({ type: 'saved', agent: saved }),
    markFailed: (error: unknown) =>
      dispatch({
        type: 'failed',
        mayBeSaved:
          !(error instanceof DelegationDeclinedError) &&
          !(error instanceof SaveRefusedError) &&
          isTemporaryError(error),
      }),
    rebase,
  }
}
