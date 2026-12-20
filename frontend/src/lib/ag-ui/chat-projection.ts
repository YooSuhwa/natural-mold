import { isInboxAuthor, isSteerAuthor } from '@/lib/chat/inbox-message'
import type { Message } from '@ag-ui/core'
import { fromAgUiMessages } from '@assistant-ui/react-ag-ui'
import {
  fromThreadMessageLike,
  type ExportedMessageRepository,
  type ThreadMessage,
} from '@assistant-ui/react'
import { resolveDataUI } from '@/lib/chat/data-ui-registry'
import { recoveryErrorCode } from '@/lib/chat-runs/recovery-error'
import type { Message as MoldyMessage } from '@/lib/types'
import { parseTimestamp } from '@/lib/utils/format-relative-time'
import { approvalDecisionsForMessage, indexApprovalDecisions } from './approval-decisions'
import { applyMoldyActivitiesToHistory } from './activity-projection'
import { nestAgUiHistoryChildren } from './chat-history-children'
import { restoreAgUiInterrupts } from './chat-history-interrupts'
import type { AgUiActivitySnapshot, AgUiMessageLink, WireChatSnapshot } from './chat-history-types'

interface SavedRecord {
  readonly message: Message
  readonly link: AgUiMessageLink
  readonly childId: string | undefined
}

function addToGroup<K, V>(map: Map<K, V[]>, key: K, value: V) {
  const group = map.get(key)
  if (group) group.push(value)
  else map.set(key, [value])
}

function ownedRecords(snapshot: WireChatSnapshot): SavedRecord[] {
  const links = new Map<string, AgUiMessageLink[]>()
  for (const link of snapshot.messageLinks) addToGroup(links, link.messageId, link)
  const children = new Set(snapshot.subagents.map((child) => child.subagentRunId))
  const records: SavedRecord[] = []
  const seen = new Set<AgUiMessageLink>()
  const repeated = new Set<AgUiMessageLink>()
  for (const message of snapshot.messages) {
    const candidates = links.get(message.id) ?? []
    const matching =
      message.subagentRunId || candidates.length > 1
        ? candidates.filter((link) => link.subagentRunId === message.subagentRunId)
        : candidates
    if (matching.length !== 1) continue
    const link = matching[0]
    const childId = link.subagentRunId
    if (childId && !children.has(childId)) continue
    if (seen.has(link)) repeated.add(link)
    seen.add(link)
    records.push({ message, link, childId })
  }
  return records.filter(({ link }) => !repeated.has(link))
}

function rootedIds(records: ReadonlyMap<string, SavedRecord>): Set<string> {
  const valid = new Set<string>()
  const invalid = new Set<string>()
  for (const id of records.keys()) {
    const path = new Set<string>()
    let next: string | null = id
    while (next !== null && !valid.has(next) && !invalid.has(next) && !path.has(next)) {
      path.add(next)
      const record = records.get(next)
      if (!record) break
      next = record.link.parentMessageId
    }
    const target = next === null || valid.has(next) ? valid : invalid
    for (const visited of path) target.add(visited)
  }
  return valid
}

function isReplayed({ message, link }: SavedRecord, snapshot: WireChatSnapshot): boolean {
  return (
    (message.role !== 'user' || isSteerAuthor(message.name)) &&
    snapshot.activeRunId !== null &&
    (link.runId === snapshot.activeRunId ||
      (snapshot.physicalRunId !== null && link.physicalRunId === snapshot.physicalRunId))
  )
}

function scopedExtras(
  records: readonly SavedRecord[],
  activities: readonly AgUiActivitySnapshot[],
) {
  const byId = new Map(records.map((record) => [record.message.id, record]))
  const aliases = new Map<string, SavedRecord[]>()
  const calls = new Map<string, SavedRecord[]>()
  const extras = new Map<string, Message[]>()
  for (const record of records) {
    if (record.message.role !== 'assistant') continue
    addToGroup(aliases, record.message.id, record)
    for (const call of record.message.toolCalls ?? []) addToGroup(calls, call.id, record)
    if (record.link.uiMessageId && record.link.uiMessageId !== record.message.id)
      addToGroup(aliases, record.link.uiMessageId, record)
  }
  for (const { message, link } of records) {
    if (message.role !== 'tool') continue
    let parent = link.parentMessageId
    const visited = new Set<string>()
    while (parent && !visited.has(parent)) {
      visited.add(parent)
      const ancestor = byId.get(parent)
      if (!ancestor || ancestor.message.role === 'user') break
      if (
        ancestor.message.role === 'assistant' &&
        ancestor.message.toolCalls?.some((call) => call.id === message.toolCallId)
      ) {
        addToGroup(extras, parent, message)
        break
      }
      parent = ancestor.link.parentMessageId
    }
  }
  for (const activity of activities) {
    if (typeof activity.content.type !== 'string') continue
    const content = activity.content
    const ownerIds = [
      activity.parentMessageId,
      content.public_message_id,
      content.message_id,
    ].filter((claim) => claim != null)
    const publicCallId = content.public_tool_call_id
    const toolBound =
      publicCallId != null || content.tool_call_id != null || activity.parentToolCallId != null
    let candidates: readonly SavedRecord[] | undefined
    if (toolBound) {
      if (!activity.physicalRunId || typeof publicCallId !== 'string' || !publicCallId) continue
      if (activity.parentToolCallId && activity.parentToolCallId !== publicCallId) continue
      candidates = calls.get(publicCallId)
    } else if (typeof ownerIds[0] === 'string') {
      candidates = aliases.get(ownerIds[0])
    }
    const owners = candidates?.filter(
      ({ link, childId }) =>
        childId === activity.subagentRunId &&
        (!activity.physicalRunId || link.physicalRunId === activity.physicalRunId) &&
        (content.run_id == null || link.runId === content.run_id),
    )
    if (owners?.length !== 1) continue
    const owner = owners[0]
    if (!ownerIds.every((id) => id === owner.message.id || id === owner.link.uiMessageId)) continue
    const resolved = resolveDataUI(activity.content.type, content.props)
    if (!resolved) continue
    addToGroup(extras, owner.message.id, {
      id: activity.messageId,
      role: 'activity',
      activityType: activity.activityType,
      subagentRunId: activity.subagentRunId,
      content: {
        type: activity.content.type,
        props: resolved.props,
        public_message_id: owner.message.id,
        ...(toolBound && { public_tool_call_id: publicCallId }),
      },
    })
  }
  return extras
}

function restoredRoot(
  record: SavedRecord,
  extra: readonly Message[],
  selectedCheckpoint: string | null,
  row?: MoldyMessage,
  approvals?: ReturnType<typeof approvalDecisionsForMessage>,
  outputPolicyVersion?: string,
): ThreadMessage {
  const [like] = fromAgUiMessages([record.message, ...extra], {
    showThinking: false,
    joinAdjacentAssistantMessages: false,
  })
  const { link } = record
  const created = link.createdAt ?? row?.created_at
  const timestamp = created ? parseTimestamp(created).getTime() : 0
  const checkpoints = link.siblingCheckpointIds ?? row?.sibling_checkpoint_ids
  const checkpointId = link.checkpointId ?? row?.branch_checkpoint_id
  const branchIndex = link.siblingCheckpointIds
    ? link.siblingCheckpointIds.indexOf(selectedCheckpoint ?? '')
    : (row?.branch_index ?? checkpoints?.indexOf(checkpointId ?? '') ?? -1)
  const custom = {
    ...like.metadata?.custom,
    ...(record.message.role === 'user' && {
      moldyOutputPolicyVersion: outputPolicyVersion ?? null,
      ...(record.message.name === 'moldy_goal_followup' && { isGoalFollowup: true }),
    }),
    ...(record.message.role === 'user' && isSteerAuthor(record.message.name) && { isSteer: true }),
    ...(record.message.role === 'user' &&
      isInboxAuthor(record.message.name) && { isInboxInput: true }),
    ...(approvals && { moldyToolApprovalDecisions: Object.fromEntries(approvals.decisions) }),
    ...(selectedCheckpoint && { moldySelectedCheckpointId: selectedCheckpoint }),
    ...(record.message.role === 'assistant' &&
      link.connectionSkipped?.length && { connectionSkipped: link.connectionSkipped }),
    ...(link.uiMessageId && { publicMessageId: link.uiMessageId }),
    ...(checkpointId && { branchCheckpointId: checkpointId }),
    ...(link.parentCheckpointId && { parentCheckpointId: link.parentCheckpointId }),
    ...(checkpoints &&
      checkpoints.length > 1 &&
      Number.isInteger(branchIndex) &&
      branchIndex >= 0 &&
      branchIndex < checkpoints.length && {
        siblingCheckpointIds: checkpoints,
        branchIndex,
        branchTotal: checkpoints.length,
        activeBranchId: link.uiMessageId,
      }),
  }
  const rating = like.role === 'assistant' ? row?.feedback?.rating : undefined
  const restored = fromThreadMessageLike(
    {
      ...like,
      ...(like.status?.type === 'requires-action' &&
        like.status.reason === 'tool-calls' && {
          status: { type: 'complete', reason: 'unknown' } as const,
        }),
      id: record.message.id,
      createdAt: new Date(Number.isFinite(timestamp) ? timestamp : 0),
      metadata: {
        ...like.metadata,
        custom,
        ...(rating && { submittedFeedback: { type: rating === 'up' ? 'positive' : 'negative' } }),
      },
    },
    record.message.id,
    { type: 'complete', reason: 'stop' },
  )
  if (restored.role !== 'assistant' || !approvals?.skillOutcomes.size) return restored
  return {
    ...restored,
    content: restored.content.map((part) => {
      if (part.type !== 'tool-call' || part.toolName !== 'execute_in_skill') return part
      const outcome = approvals.skillOutcomes.get(part.toolCallId)
      if (!outcome) return part
      return {
        ...part,
        providerMetadata: {
          ...part.providerMetadata,
          moldy: { ...part.providerMetadata?.moldy, approvedSkillOutcome: outcome },
        },
      }
    }),
  }
}

export function buildAgUiChatRepository(
  snapshot: WireChatSnapshot,
  serverMessages: readonly MoldyMessage[],
): ExportedMessageRepository {
  const records = ownedRecords(snapshot)
  const roots = new Map(records.filter((r) => !r.childId).map((r) => [r.message.id, r]))
  const valid = rootedIds(roots)
  const visible = records.filter(
    (r) => (r.childId || valid.has(r.message.id)) && !isReplayed(r, snapshot),
  )
  const serverRows = serverMessages.filter((row) => row.conversation_id === snapshot.threadId)
  const byPublicId = new Map(serverRows.map((row) => [row.id, row]))
  const cardGroups = new Map<string | undefined, AgUiActivitySnapshot[]>()
  for (const activity of snapshot.activities) {
    if (activity.activityType === 'moldy.ui_data')
      addToGroup(cardGroups, activity.subagentRunId, activity)
  }
  const groups = new Map<string | undefined, SavedRecord[]>()
  for (const record of visible) addToGroup(groups, record.childId, record)

  const selectedRoots = new Set<string>()
  let selected = snapshot.checkpointId ? snapshot.activeTipMessageId : null
  while (selected && valid.has(selected)) {
    selectedRoots.add(selected)
    selected = roots.get(selected)?.link.parentMessageId ?? null
  }
  const children = new Map(snapshot.subagents.map((child) => [child.subagentRunId, child]))
  function selectedIssuer(record: SavedRecord): boolean {
    if (!record.childId) return selectedRoots.has(record.message.id)
    const visited = new Set<string>()
    let child = children.get(record.childId)
    while (child && !visited.has(child.subagentRunId)) {
      if (!child.parentSubagentRunId)
        return !!child.parentMessageId && selectedRoots.has(child.parentMessageId)
      visited.add(child.subagentRunId)
      child = children.get(child.parentSubagentRunId)
    }
    return false
  }
  const decisions = indexApprovalDecisions(snapshot.approvalDecisions ?? [])
  const rootMessages: ThreadMessage[] = []
  const childRecords: {
    subagentRunId: string
    message: Message
    approvals?: NonNullable<ReturnType<typeof approvalDecisionsForMessage>>['decisions']
  }[] = []
  for (const [childId, group] of groups) {
    const extras = scopedExtras(group, cardGroups.get(childId) ?? [])
    for (const record of group) {
      if (record.message.role !== 'user' && record.message.role !== 'assistant') continue
      const extra = extras.get(record.message.id) ?? []
      const approvals =
        decisions.size && selectedIssuer(record)
          ? approvalDecisionsForMessage(record.message, record.link, decisions)
          : undefined
      if (childId) {
        childRecords.push(
          { subagentRunId: childId, message: record.message, approvals: approvals?.decisions },
          ...extra.map((message) => ({ subagentRunId: childId, message })),
        )
      } else {
        const row = record.link.uiMessageId ? byPublicId.get(record.link.uiMessageId) : undefined
        rootMessages.push(
          restoredRoot(
            record,
            extra,
            snapshot.checkpointId,
            row?.role === record.message.role ? row : undefined,
            approvals,
            snapshot.outputPolicyVersion,
          ),
        )
      }
    }
  }

  const visibleIds = new Set(rootMessages.map((message) => message.id))
  function visibleAncestor(id: string | null): string | null {
    while (id && valid.has(id) && !visibleIds.has(id))
      id = roots.get(id)?.link.parentMessageId ?? null
    return id && visibleIds.has(id) ? id : null
  }
  let headId = visibleAncestor(snapshot.activeTipMessageId)
  if (!headId && (rootMessages.length || snapshot.activeTipMessageId)) {
    return { headId: null, messages: [] }
  }
  const nested = nestAgUiHistoryChildren(rootMessages, childRecords, snapshot.subagents)
  const decorated = applyMoldyActivitiesToHistory(
    nested,
    snapshot.activities,
    serverRows,
    snapshot.messageLinks,
  )
  const restored = restoreAgUiInterrupts(decorated, snapshot.interrupts, {
    runId: snapshot.interruptRunId,
    headId,
    children: snapshot.subagents,
  })
  const failed = snapshot.failedPhysicalRunId
  const showFailure =
    failed &&
    failed === snapshot.latestPhysicalRunId &&
    (!snapshot.selectedPhysicalRunId || snapshot.selectedPhysicalRunId === failed) &&
    snapshot.runStatus === 'failed' &&
    snapshot.errorCode !== 'model_refused' &&
    snapshot.errorCode !== 'document_input_incomplete' &&
    !snapshot.activeRunId &&
    !snapshot.interruptRunId
  const recoveryError = showFailure ? recoveryErrorCode(snapshot.errorCode) : undefined
  const messages = restored.map((message) => {
    const link = roots.get(message.id)?.link
    const parentId = visibleAncestor(link?.parentMessageId ?? null)
    if (!visibleIds.has(message.id) && message.metadata.custom.moldyInterruptParentId === headId) {
      const pendingParent = headId
      headId = message.id
      return { message, parentId: pendingParent }
    }
    if (
      message.role === 'assistant' &&
      link?.physicalRunId &&
      (link.unconfirmedEffect === true ||
        (recoveryError === 'recovery_effect_unconfirmed' && link.physicalRunId === failed))
    ) {
      const { metadata } = message
      const custom = { ...metadata.custom, unconfirmedEffect: true }
      return { message: { ...message, metadata: { ...metadata, custom } }, parentId }
    }
    return { message, parentId }
  })
  if (showFailure) {
    const id = `moldy-failed-${failed}`
    if (!visibleIds.has(id)) {
      const connection = snapshot.connection?.requirements
      messages.push({
        parentId: headId,
        message: fromThreadMessageLike(
          {
            id,
            role: 'assistant',
            content: [],
            metadata: {
              custom: {
                terminalNotice: 'failed',
                recoveryError,
                ...(connection && { connection }),
                providerFailure:
                  snapshot.errorCode === 'provider_budget_exceeded' ||
                  snapshot.errorCode === 'llm_credential_required' ||
                  snapshot.errorCode === 'provider_timeout'
                    ? snapshot.errorCode
                    : undefined,
              },
            },
          },
          id,
          { type: 'incomplete', reason: 'error' },
        ),
      })
      headId = id
    }
  }
  return { headId, messages }
}
