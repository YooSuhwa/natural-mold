'use client'

import { useId } from 'react'
import { useTranslations } from 'next-intl'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'
import {
  SettingBlockNote,
  useMySettingBlock,
} from '@/features/feature-settings/components/setting-block-note'
import { hasPositiveContextWindow } from '@/lib/agents/runtime-policy-validation'
import {
  AGENTS_ASYNC_SUBAGENTS,
  CHAT_CONVERSATION_MESSAGES,
  CHAT_GOALS,
  CHAT_PAST_CONVERSATIONS,
} from '@/lib/hooks/use-feature-settings'
import type {
  AsyncSubagentV1,
  ReferencePolicyV1,
  RuntimePolicyV1,
} from '@/lib/types/runtime-policy'
import type { LinkedSubAgent } from './use-linked-sub-agents'

export type RuntimePolicySettingsSurface = 'existing-agent' | 'new-agent'

export interface RuntimePolicySettingsProps {
  readonly value: RuntimePolicyV1 | null
  readonly onValueChange: (value: RuntimePolicyV1 | null) => void
  readonly contextWindow: number | null
  readonly surface: RuntimePolicySettingsSurface
  readonly collapsible?: boolean
  /** The agent's connected subagents: each can be allowed to run in the background. */
  readonly subAgents?: readonly LinkedSubAgent[]
}

const NO_SUB_AGENTS: readonly LinkedSubAgent[] = []
const DEFAULT_ASYNC_SUBAGENT: AsyncSubagentV1 = { notify_parent: true, update_strategy: 'enqueue' }

const CUSTOM_RUNTIME_POLICY: RuntimePolicyV1 = {
  version: 1,
  filesystem: { mode: 'artifact_write' },
  todo: { enabled: true },
  summarization: { mode: 'auto' },
}

function createCustomRuntimePolicy(): RuntimePolicyV1 {
  return {
    version: CUSTOM_RUNTIME_POLICY.version,
    filesystem: { ...CUSTOM_RUNTIME_POLICY.filesystem },
    todo: { ...CUSTOM_RUNTIME_POLICY.todo },
    summarization: { ...CUSTOM_RUNTIME_POLICY.summarization },
  }
}

function updateFilesystem(
  policy: RuntimePolicyV1,
  mode: RuntimePolicyV1['filesystem']['mode'],
): RuntimePolicyV1 {
  return { ...policy, filesystem: { mode } }
}

function updateTodo(policy: RuntimePolicyV1, enabled: boolean): RuntimePolicyV1 {
  return { ...policy, todo: { enabled } }
}

function updateReference(policy: RuntimePolicyV1, change: ReferencePolicyV1): RuntimePolicyV1 {
  // Only what differs from the default is stored: past conversations are connected and
  // requests to other conversations are not, so those keys are removed instead of set.
  const pastConversations =
    change.past_conversations ?? policy.reference?.past_conversations ?? true
  const conversationMessages =
    change.conversation_messages ?? policy.reference?.conversation_messages ?? false
  const rest = { ...policy }
  delete rest.reference
  if (pastConversations && !conversationMessages) return rest
  return {
    ...rest,
    reference: {
      ...(pastConversations ? {} : { past_conversations: false }),
      ...(conversationMessages ? { conversation_messages: true } : {}),
    },
  }
}

/** Goals allowed is the default: the section is stored only to turn them off. */
function updateGoals(policy: RuntimePolicyV1, enabled: boolean): RuntimePolicyV1 {
  const rest = { ...policy }
  delete rest.goals
  return enabled ? rest : { ...rest, goals: { enabled: false } }
}

/** `null` takes the subagent out; the section goes with its last subagent. */
function updateAsyncSubagent(
  policy: RuntimePolicyV1,
  agentId: string,
  next: AsyncSubagentV1 | null,
): RuntimePolicyV1 {
  const agents = { ...policy.async_subagents?.agents }
  if (next) agents[agentId] = next
  else delete agents[agentId]
  const rest = { ...policy }
  delete rest.async_subagents
  return Object.keys(agents).length > 0 ? { ...rest, async_subagents: { agents } } : rest
}

function updateSummarization(
  policy: RuntimePolicyV1,
  mode: RuntimePolicyV1['summarization'],
): RuntimePolicyV1 {
  return { ...policy, summarization: mode }
}

export function RuntimePolicySettings({
  value,
  onValueChange,
  contextWindow,
  surface,
  collapsible = false,
  subAgents = NO_SUB_AGENTS,
}: RuntimePolicySettingsProps) {
  const t = useTranslations('agent.settings.runtimePolicy')
  const isRecommended = value === null
  const contextWindowAvailable = hasPositiveContextWindow(contextWindow)
  const balancedSelected = value?.summarization.mode === 'preset'
  const invalidBalancedSelection = balancedSelected && !contextWindowAvailable
  const controlDisabled = isRecommended
  const balancedHelpId = 'runtime-policy-balanced-help'
  // A feature the organization does not have on: the control is locked and says why, and the
  // agent's saved value stays as it is so it works again once the feature is turned on.
  const pastBlock = useMySettingBlock(CHAT_PAST_CONVERSATIONS, 'agent')
  const messagesBlock = useMySettingBlock(CHAT_CONVERSATION_MESSAGES, 'agent')
  const asyncBlock = useMySettingBlock(AGENTS_ASYNC_SUBAGENTS, 'agent')
  const goalsBlock = useMySettingBlock(CHAT_GOALS, 'agent')
  const goalsNoteId = useId()
  const pastNoteId = useId()
  const messagesNoteId = useId()
  const asyncNoteId = useId()
  const asyncDisabled = controlDisabled || asyncBlock !== null
  const asyncDescribedBy = asyncBlock ? asyncNoteId : undefined

  function selectCustomPolicy() {
    if (!isRecommended) return
    onValueChange(createCustomRuntimePolicy())
  }

  function selectRecommendedPolicy() {
    onValueChange(null)
  }

  function changeFilesystem(mode: RuntimePolicyV1['filesystem']['mode']) {
    if (!value) return
    onValueChange(updateFilesystem(value, mode))
  }

  function changeTodo(enabled: boolean) {
    if (!value) return
    onValueChange(updateTodo(value, enabled))
  }

  function changeReference(change: ReferencePolicyV1) {
    if (!value) return
    onValueChange(updateReference(value, change))
  }

  function changeGoals(enabled: boolean) {
    if (!value) return
    onValueChange(updateGoals(value, enabled))
  }

  function changeAsyncSubagent(agentId: string, next: AsyncSubagentV1 | null) {
    if (!value) return
    onValueChange(updateAsyncSubagent(value, agentId, next))
  }

  function changeSummarization(mode: RuntimePolicyV1['summarization']) {
    if (!value) return
    onValueChange(updateSummarization(value, mode))
  }

  const settings = (
    <section aria-labelledby="runtime-policy-title" className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-col gap-1">
          <h3 id="runtime-policy-title" className="font-semibold">
            {t('title')}
          </h3>
          <p className="moldy-ui-caption text-muted-foreground">{t('description')}</p>
        </div>
        <Badge variant="outline" className="moldy-ui-micro">
          {isRecommended ? t('sourceRecommended') : t('sourceCustom')}
        </Badge>
      </div>

      <fieldset>
        <legend className="sr-only">{t('modeLabel')}</legend>
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            variant={isRecommended ? 'secondary' : 'outline'}
            size="sm"
            aria-pressed={isRecommended}
            onClick={selectRecommendedPolicy}
          >
            {t('recommended')}
          </Button>
          <Button
            type="button"
            variant={isRecommended ? 'outline' : 'secondary'}
            size="sm"
            aria-pressed={!isRecommended}
            onClick={selectCustomPolicy}
          >
            {t('custom')}
          </Button>
        </div>
      </fieldset>

      <div className="moldy-muted-panel flex flex-col gap-4 p-3">
        <fieldset disabled={controlDisabled} className="flex flex-col gap-4 disabled:opacity-60">
          <legend className="sr-only">{t('custom')}</legend>

          <div className="flex flex-col gap-2">
            <span className="font-medium">{t('todo.title')}</span>
            <div className="flex items-center justify-between gap-3">
              <p className="moldy-ui-caption text-muted-foreground">{t('todo.description')}</p>
              <Switch
                disabled={controlDisabled}
                checked={value?.todo.enabled ?? true}
                onCheckedChange={changeTodo}
                aria-label={t('todo.label')}
              />
            </div>
          </div>

          <div className="flex flex-col gap-2">
            <span className="font-medium">{t('pastConversations.title')}</span>
            <div className="flex items-center justify-between gap-3">
              <p className="moldy-ui-caption text-muted-foreground">
                {t('pastConversations.description')}
              </p>
              <Switch
                disabled={controlDisabled || pastBlock !== null}
                checked={value?.reference?.past_conversations ?? true}
                onCheckedChange={(enabled) => changeReference({ past_conversations: enabled })}
                aria-label={t('pastConversations.label')}
                aria-describedby={pastBlock ? pastNoteId : undefined}
              />
            </div>
            {pastBlock ? (
              <SettingBlockNote id={pastNoteId} block={pastBlock} className="moldy-ui-caption" />
            ) : null}
          </div>

          <div className="flex flex-col gap-2">
            <span className="font-medium">{t('conversationMessages.title')}</span>
            <div className="flex items-center justify-between gap-3">
              <p className="moldy-ui-caption text-muted-foreground">
                {t('conversationMessages.description')}
              </p>
              <Switch
                disabled={controlDisabled || messagesBlock !== null}
                checked={value?.reference?.conversation_messages ?? false}
                onCheckedChange={(enabled) => changeReference({ conversation_messages: enabled })}
                aria-label={t('conversationMessages.label')}
                aria-describedby={messagesBlock ? messagesNoteId : undefined}
              />
            </div>
            {messagesBlock ? (
              <SettingBlockNote
                id={messagesNoteId}
                block={messagesBlock}
                className="moldy-ui-caption"
              />
            ) : null}
          </div>

          <div className="flex flex-col gap-2">
            <span className="font-medium">{t('goals.title')}</span>
            <div className="flex items-center justify-between gap-3">
              <p className="moldy-ui-caption text-muted-foreground">{t('goals.description')}</p>
              <Switch
                disabled={controlDisabled || goalsBlock !== null}
                checked={value?.goals?.enabled ?? true}
                onCheckedChange={changeGoals}
                aria-label={t('goals.label')}
                aria-describedby={goalsBlock ? goalsNoteId : undefined}
                data-testid="runtime-policy-goals"
              />
            </div>
            {goalsBlock ? (
              <SettingBlockNote id={goalsNoteId} block={goalsBlock} className="moldy-ui-caption" />
            ) : null}
          </div>

          <div className="flex flex-col gap-2">
            <span className="font-medium">{t('asyncSubagents.title')}</span>
            <p className="moldy-ui-caption text-muted-foreground">
              {t('asyncSubagents.description')}
            </p>
            {asyncBlock ? (
              <SettingBlockNote id={asyncNoteId} block={asyncBlock} className="moldy-ui-caption" />
            ) : null}
            {subAgents.length === 0 ? (
              <p className="moldy-ui-caption text-muted-foreground">{t('asyncSubagents.empty')}</p>
            ) : (
              <ul className="flex flex-col gap-2">
                {subAgents.map((agent) => {
                  const entry = value?.async_subagents?.agents[agent.id]
                  const strategyId = `runtime-policy-async-strategy-${agent.id}`
                  return (
                    <li
                      key={agent.id}
                      className="flex flex-col gap-2 rounded-lg border border-border/70 bg-background p-2"
                      data-testid={`async-subagent-${agent.id}`}
                    >
                      <div className="flex items-center justify-between gap-3">
                        <span className="min-w-0 truncate font-medium">{agent.name}</span>
                        <span className="flex shrink-0 items-center gap-2 moldy-ui-caption">
                          {t('asyncSubagents.allow')}
                          <Switch
                            disabled={asyncDisabled}
                            aria-describedby={asyncDescribedBy}
                            checked={Boolean(entry)}
                            onCheckedChange={(allowed) =>
                              changeAsyncSubagent(
                                agent.id,
                                allowed ? { ...DEFAULT_ASYNC_SUBAGENT } : null,
                              )
                            }
                            aria-label={t('asyncSubagents.allowLabel', { name: agent.name })}
                          />
                        </span>
                      </div>
                      {entry ? (
                        <>
                          <div className="flex items-center justify-between gap-3 moldy-ui-caption">
                            {t('asyncSubagents.notifyParent')}
                            <Switch
                              disabled={asyncDisabled}
                              aria-describedby={asyncDescribedBy}
                              checked={entry.notify_parent !== false}
                              onCheckedChange={(notify) =>
                                changeAsyncSubagent(agent.id, { ...entry, notify_parent: notify })
                              }
                              aria-label={t('asyncSubagents.notifyParentLabel', {
                                name: agent.name,
                              })}
                            />
                          </div>
                          <div className="flex items-center justify-between gap-3 moldy-ui-caption">
                            <label htmlFor={strategyId}>{t('asyncSubagents.updateStrategy')}</label>
                            <select
                              id={strategyId}
                              aria-label={t('asyncSubagents.updateStrategyLabel', {
                                name: agent.name,
                              })}
                              className="h-8 rounded-md border border-input bg-background px-2 text-sm"
                              disabled={asyncDisabled}
                              aria-describedby={asyncDescribedBy}
                              value={
                                entry.update_strategy === 'interrupt' ? 'interrupt' : 'enqueue'
                              }
                              onChange={(event) =>
                                changeAsyncSubagent(agent.id, {
                                  ...entry,
                                  update_strategy:
                                    event.target.value === 'interrupt' ? 'interrupt' : 'enqueue',
                                })
                              }
                            >
                              <option value="enqueue">{t('asyncSubagents.enqueue')}</option>
                              <option value="interrupt">{t('asyncSubagents.interrupt')}</option>
                            </select>
                          </div>
                        </>
                      ) : null}
                    </li>
                  )
                })}
              </ul>
            )}
          </div>

          <fieldset className="flex flex-col gap-2">
            <legend className="font-medium">{t('filesystem.title')}</legend>
            <p className="moldy-ui-caption text-muted-foreground">{t('filesystem.description')}</p>
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                variant={value?.filesystem.mode === 'inspect' ? 'secondary' : 'outline'}
                size="sm"
                aria-pressed={value?.filesystem.mode === 'inspect'}
                onClick={() => changeFilesystem('inspect')}
              >
                {t('filesystem.inspect')}
              </Button>
              <Button
                type="button"
                variant={value?.filesystem.mode === 'artifact_write' ? 'secondary' : 'outline'}
                size="sm"
                aria-pressed={value?.filesystem.mode === 'artifact_write'}
                onClick={() => changeFilesystem('artifact_write')}
              >
                {t('filesystem.artifactWrite')}
              </Button>
            </div>
          </fieldset>

          <fieldset className="flex flex-col gap-2">
            <legend className="font-medium">{t('summarization.title')}</legend>
            <p className="moldy-ui-caption text-muted-foreground">
              {t('summarization.description')}
            </p>
            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                variant={value?.summarization.mode === 'auto' ? 'secondary' : 'outline'}
                size="sm"
                aria-pressed={value?.summarization.mode === 'auto'}
                onClick={() => changeSummarization({ mode: 'auto' })}
              >
                {t('summarization.auto')}
              </Button>
              <Button
                type="button"
                variant={balancedSelected ? 'secondary' : 'outline'}
                size="sm"
                aria-pressed={balancedSelected}
                aria-describedby={contextWindowAvailable ? undefined : balancedHelpId}
                disabled={!contextWindowAvailable}
                onClick={() =>
                  changeSummarization({ mode: 'preset', preset: 'balanced_context_v1' })
                }
              >
                {t('summarization.balanced')}
              </Button>
            </div>
            {!contextWindowAvailable ? (
              <p
                id={balancedHelpId}
                className="moldy-status-surface moldy-status-warn p-2 moldy-ui-caption"
              >
                {invalidBalancedSelection
                  ? t('summarization.invalidCurrent')
                  : t('summarization.unavailable')}
              </p>
            ) : null}
          </fieldset>
        </fieldset>
      </div>

      <p className="moldy-status-surface p-2 moldy-ui-caption">
        {surface === 'existing-agent' ? t('notice.existingAgent') : t('notice.newAgent')}
      </p>
    </section>
  )

  if (!collapsible) return settings

  return (
    <details className="moldy-muted-panel p-3">
      <summary className="cursor-pointer font-medium">{t('advancedTitle')}</summary>
      <div className="pt-3">{settings}</div>
    </details>
  )
}
