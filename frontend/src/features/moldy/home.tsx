'use client'

import { toast } from 'sonner'

import styles from './home.module.css'
import { ProposedAction, type Proposal } from './proposal'
import { ContinueMain } from './handover'
import { BriefingSheet } from './briefings'
import { BuildSheet, type Build } from './build'
import { DocumentSkills, type DocumentSkill } from './document-skills'
import { useCommandCopy } from '@/components/chat/commands/use-command-copy'
import { useCommandDraft } from '@/components/chat/commands/use-command-draft'
import { useConversationTransfers } from '@/components/chat/conversation-transfers'
import { createChatCommands } from '@/lib/chat/commands/chat-command-catalog'
import { dispatchChatCommand } from '@/lib/chat/commands/chat-command-dispatch'
import { useComposerViewport } from '@/components/chat/context/use-composer-viewport'
import { ResourceContextChips } from '@/components/chat/context/resource-context-chips'
import {
  addResourceContextReference,
  removeResourceContextReference,
  type ResourceContextReference,
} from '@/lib/chat/context/resource-context'
import { useInlineChoices } from '@/components/chat/context/inline-choices'
import { ResourceLink, type SkillPair } from './resource-link'
import { SearchSheet, ConnectionSheet } from './search'
import { HomeHeader } from './home-header'
import { MainChangesLocked, useHomePanels } from './home-panels'
import { SavedDrafts } from './saved-drafts'
import { ComposerControls, type ComposerSettings, useModelProposal } from './composer-controls'
import { accessNotice, useMainAccess } from './main-access'
import { PrivateDialog } from './private'
import { WorkSheet } from './work'
import { Activity, useMemo, useRef, useState, useCallback, useEffect } from 'react'
import { useRouter } from 'next/navigation'
import { useTranslations } from 'next-intl'
import { useQuery } from '@tanstack/react-query'
import { ArrowUpIcon, PaperclipIcon, XIcon } from 'lucide-react'
import { Provider as JotaiProvider } from 'jotai'
import { ConversationDetailRail } from '@/components/chat/side-chat/side-chat-panel'
import { ChatWorkCommandConversationContext } from '@/components/chat/conversation-context'
import type { ConversationHistoryStatus } from '@/components/chat/moldy-chat-options'
import { conversationAccessDenied } from '@/lib/chat-runs/conversation-access'
import { AiAnswerNotice } from '@/components/chat/ai-answer-notice'
import { MoldyChat } from '@/components/chat/moldy-chat'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { Button } from '@/components/ui/button'
import { Skeleton } from '@/components/ui/skeleton'
import { Textarea } from '@/components/ui/textarea'
import { moldyQueryKeys } from '@/lib/query-keys/moldy'
import { mainContextSchema } from '@/lib/ag-ui/moldy-agent-input'
import { MainConversation, createHandoverDraft } from '@/lib/ag-ui/main-conversation'
import { submitDraftMessage } from '@/lib/ag-ui/use-chat-session'
import { newWebCommandId } from '@/lib/ag-ui/web-command-id'
import { apiFetch, ApiError } from '@/lib/api/client'
import { uploadFile } from '@/lib/api/uploads'
import { useSession } from '@/lib/auth/session'
import { conversationGateFailureFromError } from '@/lib/chat-runs/conversation-gate-error'
import { useDocumentUploads } from '@/lib/chat/use-document-uploads'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'

type Address = {
  agent_id: string | null
  main_conversation_id: string | null
  execution_conversation_id: string | null
  main_generation: number
  context_revision: number | null
  checkpoint_id: string | null
  capabilities: {
    access_v1?: boolean
    composer_refs_v1?: boolean
    main_context_v1: boolean
    protected_text_actions: string[]
  }
}
type Home = Address & {
  access?: unknown
  handover_required?: boolean
  skill_pair?: SkillPair
  proposal?: Proposal
  status: 'ready' | 'restricted' | 'setup_required'
  can_start_self_task: boolean
  instruction_ref: string | null
  builder?: Build | null
  delegation_instruction_ref?: string | null
  builder_instruction_ref?: string | null
  document_skills?: DocumentSkill[]
  unread_work_count: number
  models: { id: string; display_name: string; context_window?: number | null }[]
  model_options?: { id: string; display_name: string }[]
  model_selection?: string
}
type Session = Address & { access_revision?: string; conversation_id: string; url: string }

function mainFor(address: Address) {
  if (!address.capabilities.main_context_v1) throw new Error('Missing main context support')
  const { main_conversation_id, main_generation, context_revision, checkpoint_id } = address
  return mainContextSchema.parse({
    main_conversation_id,
    main_generation,
    context_revision,
    checkpoint_id,
  })
}

export function MoldyHome({ initialSeparate = false }: { initialSeparate?: boolean }) {
  const { data: user } = useSession()
  const org = useActiveOrganization()
  const orgId = org.activeOrganization?.id
  if (org.isError) return <ApiErrorState error={org.error} onRetry={() => void org.refetch()} />
  if (!user || !orgId) return <Skeleton className="h-24 w-full" />
  return (
    <ScopedHome
      key={user.id + orgId}
      initialSeparate={initialSeparate}
      owner={user.id}
      orgId={orgId}
      label={user.display_name || user.name || ''}
      organization={org.activeOrganization?.name ?? ''}
    />
  )
}

function useMainUpdates(
  execution: string | null | undefined,
  refresh: () => Promise<unknown>,
  restored?: string | null,
) {
  const pending = useRef<number | null>(null)
  const running = useRef(false)
  const seen = useRef('')
  const schedule = useCallback(() => {
    if (!execution || pending.current !== null) return
    const scope = currentOrgScope()
    pending.current = window.setTimeout(() => {
      pending.current = null
      if (isOrgScopeCurrent(scope)) void refresh()
    }, 80)
  }, [execution, refresh])
  useEffect(
    () => () => {
      if (pending.current !== null) window.clearTimeout(pending.current)
      pending.current = null
      running.current = false
      seen.current = ''
    },
    [execution],
  )
  const runtime = useCallback(
    (status: 'running' | 'idle') => {
      const active = status === 'running'
      if (active === running.current) return
      running.current = active
      schedule()
    },
    [schedule],
  )
  const history = useCallback(
    (status: ConversationHistoryStatus) => {
      if (!status.ready || status.failed || status.conversationId !== execution) return
      const stamp = JSON.stringify([status.runId, status.messageCount, status.runStatus])
      if (seen.current === stamp) return
      const known =
        !seen.current &&
        !running.current &&
        !!restored &&
        restored === status.runId &&
        status.runStatus === 'completed'
      seen.current = stamp
      if (!known) schedule()
    },
    [execution, schedule, restored],
  )
  return {
    onStreamEnd: schedule,
    onHistoryChange: history,
    onRuntimeStatusChange: runtime,
    onNewMessageAccepted: schedule,
  }
}

function ScopedHome({
  initialSeparate,
  owner,
  orgId,
  label,
  organization,
}: {
  owner: string
  orgId: string
  label: string
  organization: string
  initialSeparate: boolean
}) {
  const t = useTranslations('moldyHome')
  const panels = useHomePanels()
  const setSurface = useComposerViewport<HTMLElement>()
  const [editing, setEditing] = useState(false)
  const [keepDraft, setKeepDraft] = useState(false)
  const [recovery, setRecovery] = useState<{
    text: string
    execution: string
    mainId: string
    generation: number
    agent: string
    revision: number
  } | null>(null)
  const [topic, setTopic] = useState<'main' | 'separate' | undefined>(
    initialSeparate ? 'separate' : undefined,
  )
  const returnHome = () => {
    setTopic('main')
    if (initialSeparate) window.history.replaceState(null, '', '/')
  }
  const separate = topic === 'separate'
  const newTopic = () => setTopic('separate')
  const [sending, setSending] = useState(false)
  const query = useQuery({
    queryKey: moldyQueryKeys.home(orgId, owner),
    queryFn: ({ signal }) => apiFetch<Home>('/api/moldy/home', { signal }),
    retry: false,
    refetchOnWindowFocus: false,
    gcTime: 0,
  })
  const home = query.data
  const transfers = useConversationTransfers(home?.execution_conversation_id)
  const refreshHome = query.refetch
  const [handoverDraft] = useState(createHandoverDraft)
  const denied = query.isError && conversationAccessDenied(query.error)
  useEffect(() => {
    if (denied || !home?.execution_conversation_id || home.status === 'restricted')
      handoverDraft.take()
  }, [denied, home, handoverDraft])
  const currentBinding = useMemo(
    () =>
      home?.execution_conversation_id && home.capabilities.main_context_v1
        ? {
            executionId: home.execution_conversation_id,
            model: home.models[0],
            handoverRequired: home.handover_required,
            handoverDraft,
            inlineChoices: home.capabilities.composer_refs_v1,
            main: mainFor(home),
            actions: home.capabilities.protected_text_actions,
            refresh: refreshHome,
            onMainConflict: (text: string) => {
              const scope = currentOrgScope()
              void refreshHome().then(({ data: next, isError }) => {
                if (
                  isOrgScopeCurrent(scope) &&
                  !isError &&
                  next?.status === 'ready' &&
                  next.capabilities.main_context_v1 &&
                  next.main_conversation_id &&
                  next.main_conversation_id === home.main_conversation_id &&
                  next.main_generation === home.main_generation &&
                  next.agent_id &&
                  next.agent_id === home.agent_id &&
                  next.execution_conversation_id &&
                  next.context_revision != null &&
                  home.context_revision != null &&
                  next.context_revision > home.context_revision
                ) {
                  setRecovery({
                    text,
                    execution: next.execution_conversation_id,
                    mainId: next.main_conversation_id,
                    generation: next.main_generation,
                    agent: next.agent_id,
                    revision: next.context_revision,
                  })
                }
              })
            },
            recoveredDraft:
              recovery &&
              recovery.execution === home.execution_conversation_id &&
              recovery.mainId === home.main_conversation_id &&
              recovery.generation === home.main_generation &&
              recovery.agent === home.agent_id &&
              recovery.revision === home.context_revision
                ? {
                    text: recovery.text,
                    clear: () => setRecovery((current) => (current === recovery ? null : current)),
                  }
                : undefined,
          }
        : null,
    [home, refreshHome, recovery, handoverDraft],
  )
  const access = useMainAccess({
    supported: home?.capabilities.access_v1,
    value: home?.access,
    generation: home?.main_generation,
    main: currentBinding?.main,
    conversation: home?.execution_conversation_id,
    failed: query.isError,
    fetching: query.isFetching,
    refresh: refreshHome,
  })
  const proposal = useModelProposal({
    main: currentBinding?.main,
    home,
    separate,
    busy: access.view?.model_busy,
  })
  const restored =
    access.view?.model_busy === false
      ? (home?.delegation_instruction_ref ?? home?.instruction_ref ?? home?.builder_instruction_ref)
      : null
  const updates = useMainUpdates(home?.execution_conversation_id, refreshHome, restored)
  if (query.isError && (!home || denied))
    return <ApiErrorState error={query.error} onRetry={() => void query.refetch()} />
  if (!home) return <Skeleton className="h-24 w-full" />
  const settings: ComposerSettings = {
    home,
    proposal,
    main: currentBinding?.main,
    access,
    organization,
    user: label,
    disabled: sending,
  }
  const binding = currentBinding && {
    ...currentBinding,
    accessRevision: access.supported ? access.view?.revision : undefined,
    readOnlyAccess: access.readOnly,
    blockSubmission: access.blocked || !!proposal.candidate || home.status !== 'ready',
    modelChangePending: !!proposal.candidate,
    composerControls: home.status === 'ready' ? <ComposerControls {...settings} /> : undefined,
    onAccessConflict: (code: string, text?: string) => {
      access.conflict(code)
      if (text && home.agent_id)
        setRecovery({
          text,
          execution: currentBinding.executionId,
          mainId: currentBinding.main.main_conversation_id,
          generation: currentBinding.main.main_generation,
          agent: home.agent_id,
          revision: currentBinding.main.context_revision,
        })
    },
  }
  const execution = home.execution_conversation_id
  const ready = home.status === 'ready' && home.capabilities.main_context_v1
  const keepEditor =
    home.status === 'setup_required' &&
    (editing || keepDraft || (execution && binding && !separate))
  const canManage = ready && !!execution && !!binding && !separate
  const locked = access.failedCheck || access.readOnly
  const composer = {
    scope: JSON.stringify([orgId, owner, home.main_generation]),
    home,
    settings,
    sending,
    setSending,
    setKeepDraft,
    refresh: refreshHome,
  }
  return (
    <MainChangesLocked value={locked}>
      <section
        ref={setSurface}
        data-moldy-pilot="home"
        className={
          styles.surface +
          ' mx-auto flex min-h-0 min-w-0 w-full max-w-5xl flex-1 flex-col gap-3 px-3 py-4 sm:px-6'
        }
      >
        <HomeHeader
          panels={panels}
          organization={organization}
          separate={separate}
          switchChat={separate ? returnHome : newTopic}
          switchDisabled={(!separate && !ready) || sending || keepDraft}
          privateDisabled={!ready || sending || !home.models[0]}
          documents={!!home.document_skills?.length}
          build={!!(home.builder_instruction_ref || home.builder)}
          manage={canManage}
          drafts={!!home.access}
          locked={locked}
          search={
            ready && (
              <SearchSheet
                key={JSON.stringify([execution, binding?.main, separate])}
                main={separate ? undefined : binding?.main}
                owner={owner}
                orgId={orgId}
                conversation={separate ? null : execution}
              />
            )
          }
          work={
            canManage && (
              <WorkSheet
                panel={panels.work}
                proposalKey={
                  home.proposal?.kind === 'self' && home.proposal.source === home.instruction_ref
                    ? home.proposal.request_id
                    : undefined
                }
                unread={home.unread_work_count}
                key={JSON.stringify([execution, binding.main])}
                owner={owner}
                orgId={orgId}
                execution={execution}
                main={binding.main}
                allowUpdate={!locked && binding.actions.includes('work_update')}
                source={!locked && home.can_start_self_task ? home.instruction_ref : null}
                refresh={refreshHome}
              />
            )
          }
        />
        <PrivateDialog panel={panels.private} model={home.models[0]} disabled={!ready || sending} />
        {canManage && (
          <>
            {!!home.document_skills?.length && (
              <DocumentSkills
                panel={panels.documents}
                key={execution + home.main_generation}
                items={home.document_skills}
                generation={home.main_generation}
                refresh={refreshHome}
              />
            )}
            {(home.builder_instruction_ref || home.builder) && (
              <BuildSheet
                panel={panels.build}
                key={JSON.stringify([execution, binding.main, 'builder'])}
                execution={execution}
                main={binding.main}
                source={home.builder_instruction_ref ?? null}
                builder={home.builder ?? null}
                refresh={refreshHome}
              />
            )}
            <BriefingSheet
              panel={panels.briefing}
              key={JSON.stringify([execution, binding.main, 'briefings'])}
              owner={owner}
              orgId={orgId}
              execution={execution}
              main={binding.main}
            />
            {!!home.access && (
              <SavedDrafts
                key={home.main_generation}
                panel={panels.drafts}
                owner={owner}
                orgId={orgId}
                generation={home.main_generation}
              />
            )}
            <ConnectionSheet
              key={JSON.stringify([execution, binding.main, 'manage'])}
              panel={panels.manage}
              main={binding.main}
              owner={owner}
              orgId={orgId}
              conversation={execution}
              research={
                home.delegation_instruction_ref
                  ? {
                      main: binding.main,
                      execution,
                      source: home.delegation_instruction_ref,
                      refresh: refreshHome,
                    }
                  : undefined
              }
            />
          </>
        )}
        {ready &&
          execution &&
          binding &&
          !separate &&
          !keepDraft &&
          !home.handover_required &&
          !locked &&
          home.skill_pair && (
            <div className="grid min-w-0 gap-1 px-4 text-sm">
              <p className="break-all">
                {t('resourceLink.pair', {
                  name: home.skill_pair.agent_name,
                  skill: home.skill_pair.skill_name,
                })}
              </p>
              <ResourceLink
                key={JSON.stringify([execution, binding.main, home.skill_pair])}
                main={binding.main}
                conversation={execution}
                kind="skill"
                recipient={home.skill_pair.recipient}
                target={home.skill_pair.skill.id}
                revision={home.skill_pair.skill.revision}
                refresh={refreshHome}
              />
            </div>
          )}
        {home.status === 'setup_required' && !separate && !keepDraft && home.model_selection && (
          <div className="flex flex-wrap items-center gap-1">
            <ComposerControls {...settings} />
          </div>
        )}
        {ready &&
          execution &&
          binding &&
          !separate &&
          !keepDraft &&
          !home.handover_required &&
          !locked &&
          home.proposal &&
          (home.proposal.kind !== 'self' ||
            (home.can_start_self_task && home.instruction_ref === home.proposal.source)) &&
          (home.proposal.kind !== 'delegate' ||
            home.delegation_instruction_ref === home.proposal.source) && (
            <ProposedAction
              key={JSON.stringify([execution, binding.main, home.proposal.request_id])}
              proposal={home.proposal}
              main={binding.main}
              execution={execution}
              owner={owner}
              orgId={orgId}
              refresh={refreshHome}
            />
          )}
        {ready && home.handover_required && execution && binding && !separate && !keepDraft && (
          <ContinueMain
            key={JSON.stringify([execution, binding.main])}
            conversation={execution}
            main={binding.main}
            refresh={refreshHome}
          />
        )}
        {query.isError && <ApiErrorState error={query.error} onRetry={() => void refreshHome()} />}
        {!ready && !home.model_options && (
          <div role="status" className="flex flex-wrap items-center gap-2 text-body">
            {home.status === 'restricted' ? t('restricted') : t('setup')}
            {home.status === 'setup_required' && (
              <Button variant="outline" onClick={() => void refreshHome()}>
                {t('reload')}
              </Button>
            )}
          </div>
        )}
        {(ready || keepEditor) && (
          <>
            <Activity mode={separate ? 'hidden' : 'visible'}>
              {execution && binding && home.agent_id && !editing && (separate || !keepDraft) ? (
                <JotaiProvider key={JSON.stringify([orgId, owner, execution, binding.main])}>
                  <div className="flex min-h-0 min-w-0 flex-1 overflow-hidden">
                    <div className="flex min-h-0 min-w-0 flex-1 flex-col">
                      <MainConversation value={binding}>
                        {transfers.dialogs}
                        <MoldyChat
                          preset="conversation"
                          {...updates}
                          commandActions={{
                            createNewConversation: newTopic,
                            openExportChooser: () => transfers.openExportDialog({ id: execution }),
                          }}
                          conversationId={execution}
                          agentId={home.agent_id}
                          features={{
                            steer: binding.actions.includes('steer'),
                            queue: binding.actions.includes('queue_edit'),
                          }}
                          emptyContent={<p className="text-heading">{t('title')}</p>}
                        />
                      </MainConversation>
                    </div>
                    <ChatWorkCommandConversationContext.Provider value={execution}>
                      <ConversationDetailRail conversationId={execution} />
                    </ChatWorkCommandConversationContext.Provider>
                  </div>
                </JotaiProvider>
              ) : (
                <FirstMessage
                  {...composer}
                  separate={false}
                  setEditing={setEditing}
                  onNew={keepDraft ? undefined : newTopic}
                  keepDraft={!separate && keepDraft}
                />
              )}
            </Activity>
            {topic !== undefined && (
              <Activity
                key={JSON.stringify([home.agent_id, home.main_generation])}
                mode={separate ? 'visible' : 'hidden'}
              >
                <FirstMessage {...composer} separate keepDraft={separate && keepDraft} />
              </Activity>
            )}
          </>
        )}
      </section>
    </MainChangesLocked>
  )
}

const actions = ['recent', 'projects', 'pending'] as const
type Starter = (typeof actions)[number]

function useFirstQuestions(scope: string, enabled: boolean) {
  const query = useQuery({
    queryKey: moldyQueryKeys.starters(scope),
    queryFn: ({ signal }) =>
      apiFetch<Record<Starter, boolean>>('/api/moldy/home/starters', { signal }),
    enabled,
    retry: false,
    gcTime: 0,
    refetchOnMount: 'always',
  })
  const available = enabled && query.isSuccess && query.isFetchedAfterMount ? query.data : null
  const suggestions = actions.filter((key) => available?.[key] === true)
  return [...suggestions, ...(['summary', 'report', 'help'] as const)].slice(0, 3)
}

type Attempt = {
  body?: string
  initialMode?: string
  requestId: string
  commandId: string
  session?: Session
  attachmentIds: string[]
}
function FirstMessage({
  settings,
  setEditing,
  onNew,
  scope,
  home,
  separate,
  sending,
  setSending,
  setKeepDraft,
  keepDraft,
  refresh,
}: {
  settings: ComposerSettings
  setEditing?: (value: boolean) => void
  onNew?: () => void
  home: Home
  separate: boolean
  scope: string
  sending: boolean
  setSending: (value: boolean) => void
  setKeepDraft: (value: boolean) => void
  keepDraft: boolean
  refresh: () => Promise<unknown>
}) {
  const t = useTranslations('moldyHome')
  const { access } = settings
  const accessText = useTranslations('moldyHome.access')
  const readOnly = !separate && access.readOnly
  const blocked = !separate && (access.blocked || !!settings.proposal.candidate)
  const chatText = useTranslations('chat.page')
  const gateText = useTranslations('chat.page.recovery')
  const router = useRouter()
  const firstQuestions = useFirstQuestions(
    scope,
    !separate && !keepDraft && !home.main_conversation_id,
  )
  const [text, setText] = useState('')
  const [model, setModel] = useState('auto')
  const [files, setFiles] = useState<File[]>([])
  const hasFiles = files.length > 0
  const [error, setError] = useState<unknown>()
  const [rejected, setRejected] = useState<{ text: string; files: File[]; error: unknown }>()
  const rejectedAgain = rejected && rejected.text === text.trim() && rejected.files === files
  const reason = rejectedAgain ? rejected.error : error
  const failure = conversationGateFailureFromError(reason)
  const stalePolicy = failure?.code === 'CONVERSATION_GATE_STALE_POLICY'
  const canRetry =
    failure?.notice === 'gate_unavailable' &&
    !stalePolicy &&
    reason instanceof ApiError &&
    reason.details?.retryable === true
  const mustEdit = !!failure && !canRetry
  const adapter = useDocumentUploads(true)
  const input = useRef<HTMLTextAreaElement>(null)
  const [picker, setPicker] = useState<HTMLInputElement | null>(null)
  const attempt = useRef<Attempt | undefined>(undefined)
  const busy = useRef(false)
  const tCommands = useTranslations('chat.commands')
  const commandCopy = useCommandCopy()
  const [references, setReferences] = useState<readonly ResourceContextReference[]>([])
  const contextCopy = useTranslations('chat.resourceContext')
  const draft = useCommandDraft(text, hasFiles || references.length > 0)
  const [commandError, setCommandError] = useState<string>()
  const [help, setHelp] = useState<string>()
  const canAttach = !!adapter && !readOnly && !blocked
  const openFilePicker = () => {
    if (canAttach) picker?.click()
  }
  const commands = createChatCommands(
    {
      openFilePicker: canAttach ? openFilePicker : undefined,
      createNewConversation: onNew,
      openHelp: setHelp,
    },
    commandCopy,
    tCommands('unavailable'),
  )
  function edit() {
    setEditing?.(true)
    if (!separate) access.clear()
    setCommandError(undefined)
    setHelp(undefined)
    attempt.current = undefined
    setError(undefined)
  }
  const choices = useInlineChoices({
    scope: !separate && home.capabilities.composer_refs_v1 ? scope : undefined,
    text,
    input,
    write: (value) => {
      edit()
      setText(value)
    },
    onRefs: () => {},
    resources: references.length,
    picker: {
      integrated: access.supported && !separate,
      readOnly,
      attach: canAttach ? openFilePicker : undefined,
      addReference: (value) => {
        const result = addResourceContextReference(references, value)
        if (result.kind === 'added') {
          edit()
          setReferences(result.refs)
        }
      },
    },
    disabled: sending,
    suppressTriggers: draft.hidden || (draft.recognized && !hasFiles),
  })
  async function send(plain = false) {
    if (blocked) {
      toast.message(
        settings.proposal.candidate
          ? t('finishModel')
          : accessText(access.failedCheck ? 'error' : 'wait'),
      )
      return
    }
    if (
      (readOnly && hasFiles) ||
      home.status !== 'ready' ||
      !text.trim() ||
      busy.current ||
      mustEdit ||
      changed
    )
      return
    if (!plain && draft.leading && !choices.refs) {
      if (!draft.recognized) {
        draft.askPlain()
        return
      }
      const result = await dispatchChatCommand(text, commands)
      if (result.kind === 'handled') {
        if (input.current?.value === text) setText('')
      } else if (result.kind === 'blocked') {
        setCommandError(
          result.reason === 'arguments-not-supported'
            ? tCommands('argumentsNotSupported')
            : (result.message ?? tCommands('unknown')),
        )
      }
      return
    }
    draft.clearChoice()
    const scope = currentOrgScope()
    busy.current = true
    setSending(true)
    setError(undefined)
    setEditing?.(true)
    if (
      !separate &&
      access.first &&
      attempt.current &&
      attempt.current.initialMode !== access.initialMode
    )
      attempt.current = undefined
    const current: Attempt = attempt.current ?? {
      initialMode: access.initialMode,
      attachmentIds: [],
      requestId: crypto.randomUUID(),
      commandId: newWebCommandId(),
    }
    attempt.current = current
    try {
      current.body ??= JSON.stringify({
        request_id: current.requestId,
        mode: separate ? 'separate' : 'main',
        intent: hasFiles ? 'upload' : 'send',
        ...(!separate && { expected_generation: home.main_generation }),
        ...(!separate &&
          access.supported &&
          !home.execution_conversation_id && { initial_access: access.initialMode }),
        ...(!home.execution_conversation_id &&
          (model !== 'auto' || access.supported) && {
            model_id: model !== 'auto' ? model : home.models[0]?.id,
          }),
      })
      current.session ??= await apiFetch<Session>('/api/moldy/sessions', {
        method: 'POST',
        body: current.body,
      })
      if (!isOrgScopeCurrent(scope)) return
      const session = current.session
      const conversationId = separate ? session.conversation_id : session.execution_conversation_id
      if (!conversationId) throw new Error('Missing execution conversation')
      const revision = !separate && access.supported ? session.access_revision : undefined
      if (!separate && access.supported && home.main_generation !== session.main_generation)
        throw new ApiError(409, 'ACCESS_CHANGED', accessText('changed'))
      if (
        !separate &&
        access.supported &&
        (!session.capabilities.access_v1 ||
          !revision ||
          (home.execution_conversation_id &&
            (conversationId !== home.execution_conversation_id ||
              revision !== access.view?.revision)))
      ) {
        throw new ApiError(409, 'ACCESS_CHANGED', accessText('changed'))
      }
      for (const file of files.slice(current.attachmentIds.length)) {
        if (!isOrgScopeCurrent(scope)) return
        const result = revision
          ? await uploadFile(file, undefined, { conversationId, accessRevision: revision })
          : await uploadFile(file)
        current.attachmentIds.push(result.id)
      }
      if (!isOrgScopeCurrent(scope)) return
      if ((choices.refs || references.length) && !session.capabilities.composer_refs_v1)
        throw new Error('Selection unavailable')
      await submitDraftMessage(conversationId, separate ? undefined : mainFor(session), {
        ...(revision && { accessRevision: revision }),
        ...(choices.refs ? { composerRefs: choices.refs } : {}),
        ...(references.length ? { resourceContext: { resources: references } } : {}),
        id: current.commandId,
        text,
        attachmentIds: current.attachmentIds,
      })
      if (!isOrgScopeCurrent(scope)) return
      if (separate) router.push(session.url)
      else {
        await refresh()
        setEditing?.(false)
      }
      setKeepDraft(false)
    } catch (reason) {
      if (isOrgScopeCurrent(scope)) {
        setKeepDraft(true)
        setError(reason)
        if (reason instanceof ApiError && reason.code?.startsWith('ACCESS_')) {
          attempt.current = undefined
          await refresh()
        }
        const gate = conversationGateFailureFromError(reason)
        if (gate && gate.notice !== 'gate_unavailable')
          setRejected({ text: text.trim(), files, error: reason })
      }
    } finally {
      busy.current = false
      setSending(false)
    }
  }
  const accessError =
    error instanceof ApiError && error.code?.startsWith('ACCESS_')
      ? accessNotice(error.code)
      : undefined
  const changed =
    !accessError && !failure && error instanceof ApiError && [404, 409].includes(error.status)
  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-y-auto">
      <div
        data-moldy-first-panel
        className="mx-auto my-auto flex w-full min-w-0 max-w-3xl flex-col gap-4 py-6"
      >
        <h2 className="text-heading">{t('title')}</h2>
        {!separate && home.execution_conversation_id && !keepDraft && !sending && (
          <p role="status" className="text-body">
            {accessText('newDraft')}
          </p>
        )}
        <div
          data-moldy-first-composer
          className="moldy-chat-card flex min-w-0 flex-col gap-2 p-2 @container"
        >
          <div data-main-selections>
            {files.length > 0 && (
              <div className="flex min-w-0 flex-wrap gap-1.5 px-2">
                {files.map((file, index) => (
                  <Button
                    key={index}
                    variant="outline"
                    type="button"
                    className="min-h-11 min-w-0 max-w-full gap-1.5"
                    disabled={sending}
                    aria-label={t('add.remove', { name: file.name })}
                    onClick={() => {
                      edit()
                      setFiles((value) => value.filter((_, i) => i !== index))
                    }}
                  >
                    <PaperclipIcon aria-hidden />
                    <span className="truncate">{file.name}</span>
                    <XIcon aria-hidden />
                  </Button>
                ))}
              </div>
            )}
            {choices.panel}
            <ResourceContextChips
              references={references}
              labels={{
                file: contextCopy('file'),
                artifact: contextCopy('artifact'),
                skill: contextCopy('skill'),
                conversation: contextCopy('conversation'),
              }}
              removeLabel={(label) => contextCopy('remove', { label })}
              onRemove={(ref) => {
                edit()
                setReferences(removeResourceContextReference(references, ref))
              }}
            />
          </div>
          <Textarea
            ref={input}
            className="min-h-16 resize-none border-0 bg-transparent px-3.5 py-2.5 shadow-none dark:bg-transparent"
            value={text}
            disabled={sending}
            aria-label={t('hint')}
            placeholder={t('hint')}
            onPaste={draft.onPaste}
            onChange={(event) => {
              draft.onChange(event)
              edit()
              setText(event.target.value)
            }}
            onKeyDown={(event) => {
              if (
                event.key === 'Enter' &&
                !event.shiftKey &&
                !event.nativeEvent.isComposing &&
                event.keyCode !== 229
              ) {
                event.preventDefault()
                if (!changed) void send()
              }
            }}
          />
          {commandError && (
            <p role="status" className="text-sm">
              {commandError}
            </p>
          )}
          {draft.offerPlain && (
            <div role="status" className="flex flex-wrap items-center gap-2 text-sm">
              <span>{tCommands('unknown')}</span>
              <Button
                type="button"
                size="sm"
                variant="outline"
                disabled={sending}
                onClick={() => void send(true)}
              >
                {tCommands('sendAsText')}
              </Button>
            </div>
          )}
          {help !== undefined && (
            <ul aria-label={tCommands('ariaLabel')} className="space-y-1 text-sm">
              {commands
                .filter((item) => item.id.includes(help.toLowerCase()))
                .map((item) => (
                  <li key={item.id}>
                    <strong>{item.label}</strong> {item.description}{' '}
                    {item.availability.kind === 'disabled' && item.availability.reason}
                  </li>
                ))}
            </ul>
          )}
          <div data-composer-actions className="flex min-w-0 flex-wrap items-center gap-1">
            <input
              type="file"
              multiple
              hidden
              ref={setPicker}
              aria-label={t('attach')}
              accept={adapter?.accept}
              onChange={(event) => {
                const selected = Array.from(event.target.files ?? [])
                if (selected.length && canAttach) {
                  edit()
                  setFiles((value) => [...value, ...selected])
                }
                event.target.value = ''
              }}
            />
            {choices.add ?? (
              <Button
                className="min-h-11 transition-colors"
                variant="ghost"
                disabled={sending || !canAttach}
                onClick={openFilePicker}
              >
                <PaperclipIcon aria-hidden />
                {t('attach')}
              </Button>
            )}
            {!(
              home.status === 'setup_required' &&
              !separate &&
              !keepDraft &&
              home.model_selection
            ) && (
              <ComposerControls
                {...settings}
                separate={separate}
                initial={{
                  model,
                  choose: (value) => {
                    edit()
                    setModel(value)
                  },
                }}
              />
            )}
            <Button
              className="ml-auto size-11 shrink-0 rounded-full transition-colors"
              aria-label={sending ? t('busy') : t('send')}
              disabled={
                blocked ||
                !!(readOnly && hasFiles) ||
                home.status !== 'ready' ||
                sending ||
                !text.trim() ||
                changed ||
                mustEdit
              }
              onClick={() => void send()}
            >
              <ArrowUpIcon aria-hidden />
            </Button>
          </div>
        </div>
        <AiAnswerNotice />
        {readOnly && hasFiles && (
          <p role="status" className="text-body">
            {accessText('readFile')}
          </p>
        )}
        {accessError ? (
          <p role="alert" className="text-body">
            {accessText(accessError)}
          </p>
        ) : failure ? (
          <div role="alert" className="space-y-2 text-body">
            <p>{stalePolicy ? t('policyChanged') : gateText(failure.notice)}</p>
            {canRetry ? (
              <Button variant="outline" disabled={sending} onClick={() => void send()}>
                {t('retry')}
              </Button>
            ) : (
              <>
                {!stalePolicy && <p>{t('notSent')}</p>}
                <Button
                  variant="outline"
                  onClick={() => {
                    if (stalePolicy) edit()
                    input.current?.focus()
                  }}
                >
                  {stalePolicy ? t('review') : t('edit')}
                </Button>
              </>
            )}
          </div>
        ) : changed ? (
          <div role="alert">
            {error instanceof ApiError && error.code === 'MOLDY_MODEL_REQUIRED'
              ? t('chooseReplacement')
              : t('changed')}{' '}
            <Button
              variant="outline"
              onClick={async () => {
                await refresh()
                edit()
              }}
            >
              {t('reload')}
            </Button>
          </div>
        ) : error instanceof ApiError && error.code === 'llm_credential_required' ? (
          <div role="alert" className="space-y-2 text-body">
            <p>{t('firstMessageKey')}</p>
            <div className="flex flex-wrap items-center gap-2">
              <a
                className="text-primary-strong-text underline"
                href="/settings/credentials"
                target="_blank"
                rel="noopener noreferrer"
              >
                {chatText('addKey')}
              </a>
              <Button variant="outline" disabled={sending} onClick={() => void send()}>
                {chatText('retryMessage')}
              </Button>
            </div>
          </div>
        ) : error != null ? (
          <ApiErrorState error={error} onRetry={() => void send()} />
        ) : null}
        {keepDraft && (
          <Button
            variant="ghost"
            disabled={sending}
            onClick={() => {
              edit()
              setFiles([])
              setText('')
              setRejected(undefined)
              setEditing?.(false)
              setKeepDraft(false)
              input.current?.focus()
            }}
          >
            {t('discard')}
          </Button>
        )}
        <div className="flex flex-wrap gap-2">
          {firstQuestions.map((key) => (
            <Button
              key={key}
              className="transition-colors"
              variant="outline"
              disabled={
                sending || hasFiles || text.length > 0 || references.length > 0 || keepDraft
              }
              onClick={() => {
                edit()
                setText(t(key))
                input.current?.focus()
              }}
            >
              {t(key)}
            </Button>
          ))}
        </div>
      </div>
    </div>
  )
}
