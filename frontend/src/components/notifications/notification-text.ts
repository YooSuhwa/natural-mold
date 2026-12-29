import type { NotificationView, WorkNotificationKind } from '@/lib/types/notification'

type Translate = (key: string, values?: Record<string, string>) => string

const WORK_MESSAGES = {
  'chat_goal.completed': 'kinds.goalCompleted',
  'chat_goal.blocked': 'kinds.goalBlocked',
  'chat_task.completed': 'kinds.taskCompleted',
} as const satisfies Record<WorkNotificationKind, string>

export function isWorkNotification(kind: string): kind is keyof typeof WORK_MESSAGES {
  return Object.hasOwn(WORK_MESSAGES, kind)
}

const ROOM_APPROVAL_MESSAGES = {
  'approval.requested': 'kinds.roomApprovalRequested',
  'approval.expiring': 'kinds.roomApprovalExpiring',
  'approval.decided': 'kinds.roomApprovalDecided',
} as const

export function isRoomApprovalNotification(
  item: NotificationView,
): item is NotificationView & { kind: keyof typeof ROOM_APPROVAL_MESSAGES } {
  return item.payload.source === 'room' && Object.hasOwn(ROOM_APPROVAL_MESSAGES, item.kind)
}

const ROOM_EVENT_MESSAGES = {
  'room.mentioned': 'kinds.roomMention',
  'room.completed': 'kinds.roomCompleted',
  'room.failed': 'kinds.roomFailed',
  'room.question': 'kinds.roomQuestion',
  'room.proposal': 'kinds.roomProposal',
  'room.connection': 'kinds.roomConnection',
} as const

export function isRoomEventNotification(
  item: NotificationView,
): item is NotificationView & { kind: keyof typeof ROOM_EVENT_MESSAGES } {
  return item.target?.type === 'room_event' && Object.hasOwn(ROOM_EVENT_MESSAGES, item.kind)
}

const LEVELS = new Set(['consumer', 'viewer', 'editor', 'manager'])
const REASONS = new Set([
  'permission_revoked',
  'owner_left',
  'auth_required',
  'delegation_broken',
  'required_unavailable',
  'delegator_lost_access',
  'resource_unavailable',
])

function field(item: NotificationView, key: string): string | null {
  const value = item.payload[key]
  return typeof value === 'string' ? value : null
}

export function notificationText(item: NotificationView, t: Translate): string {
  if (isRoomEventNotification(item)) return t(ROOM_EVENT_MESSAGES[item.kind])
  if (isRoomApprovalNotification(item)) {
    return t(item.target?.accessible ? ROOM_APPROVAL_MESSAGES[item.kind] : 'workUnavailable')
  }
  if (isWorkNotification(item.kind)) {
    if (!item.target?.accessible) return t('workUnavailable')
    const message = t(WORK_MESSAGES[item.kind])
    return item.target.type === 'chat_work_transition' && item.target.name
      ? message + ' · ' + item.target.name
      : message
  }
  const target = item.target?.accessible ? (item.target.name ?? t('unnamed')) : t('hidden')
  const actor = item.actor?.display_name ?? t('someone')
  const level = field(item, 'level')
  const reason = field(item, 'reason')
  const values = {
    target,
    actor,
    level: level && LEVELS.has(level) ? t(`levels.${level}`) : t('levels.other'),
    reason: reason && REASONS.has(reason) ? t(`reasons.${reason}`) : t('reasons.other'),
    trigger: field(item, 'trigger_name') ?? t('unnamed'),
  }
  switch (item.kind) {
    case 'access_request.created':
      return item.actor?.display_name
        ? t('kinds.accessRequestCreated', values)
        : t('kinds.accessRequestCreatedNoActor', values)
    case 'access_request.decided':
      return field(item, 'decision') === 'approved'
        ? t('kinds.accessRequestApproved', values)
        : t('kinds.accessRequestDenied', values)
    case 'grant.received':
      if (!item.target?.accessible) return t('kinds.grantReceivedHidden', values)
      return item.actor?.display_name
        ? t('kinds.grantReceived', values)
        : t('kinds.grantReceivedNoActor', values)
    case 'trigger.blocked':
      return t('kinds.triggerBlocked', values)
    case 'approval.requested':
      return t('kinds.approvalRequested', values)
    case 'approval.expiring':
      return t('kinds.approvalExpiring', values)
    case 'approval.decided':
      return t('kinds.approvalDecided', values)
    case 'emergency_stop.applied':
      return t('kinds.emergencyStopApplied', values)
    case 'emergency_stop.released':
      return t('kinds.emergencyStopReleased', values)
    case 'skill.inspection': {
      const status = field(item, 'status') ?? ''
      return t(
        [
          'retry_required',
          'blocked',
          'held',
          'unassigned',
          'invalid_policy',
          'grace',
          'hold_released',
          'platform_held',
          'platform_restored',
          'expired',
        ].includes(status)
          ? 'kinds.inspection_' + status
          : 'kinds.inspection',
        values,
      )
    }
    case 'memory.consolidation_stopped':
      return t('kinds.memoryConsolidationStopped', values)
    case 'workflow.notify':
      return t('kinds.workflowNotify', { ...values, title: field(item, 'title') ?? '' })
    case 'mcp_tool.review_needed':
      return t('kinds.mcpToolReviewNeeded', values)
    case 'connection.owner_needed': {
      const date = field(item, 'expires_on')
      if (item.target?.type === 'credential_expiry') {
        if (!item.target.accessible || !date) return t('kinds.credentialUnavailable')
        return t('kinds.credentialExpiry', { ...values, date })
      }
      if (item.target?.type === 'credential_quota')
        return item.target.accessible ? t('kinds.credentialBalance', values) : t('workUnavailable')
      return t('kinds.ownerNeeded', values)
    }
    case 'delegation.broken':
      return t('kinds.delegationBroken', values)
    case 'ownership.transferred':
      return field(item, 'role') === 'previous_owner'
        ? t('kinds.ownershipPrevious', values)
        : t('kinds.ownershipNew', values)
    default:
      return t('kinds.generic', values)
  }
}
