import type { AgentTrigger, TriggerCreateRequest } from '@/lib/types'

export type ScheduleType = 'minutes' | 'one_time' | 'daily' | 'weekly' | 'monthly' | 'advanced'
export type ConversationPolicy = 'schedule_thread' | 'new_per_run' | 'selected_conversation'

export interface ScheduleFormState {
  timezone: string
  type: ScheduleType
  intervalMinutes: number
  hour: string
  minute: string
  weekdays: Set<number>
  monthDay: string
  cronExpression: string
  scheduledAt: string
}

export interface ScheduleRequestOptions {
  name: string
  inputMessage: string
  conversationPolicy: ConversationPolicy
  targetConversationId: string
  maxRuns: string
  endAt: string
  autoPauseAfterFailures: string
  maxRunsLimited: boolean
  autoPauseEnabled: boolean
  defaultMessage: string
  approvalPolicy?: ApprovalPolicy
  stopCondition?: string
  savedStopCondition?: string | null
}

export type ApprovalPolicy = 'inbox' | 'blocked'
export const DEFAULT_AUTO_PAUSE_AFTER_FAILURES = '10'
export const STOP_CONDITION_MAX_LENGTH = 500

export const WEEKDAY_KEYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] as const
export const WEEKDAY_CRON = [0, 1, 2, 3, 4, 5, 6] as const
export const INTERVAL_OPTIONS = [5, 10, 15, 20, 30, 60, 120, 240, 720, 1440]

const offsetSuffix = /(?:Z|[+-]\d\d:?\d\d)$/i

export function scheduleInstant(value: string, timeZone: string) {
  if (offsetSuffix.test(value)) return new Date(value)
  const local = value.replace(' ', 'T')
  if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d(?::\d\d(?:\.\d+)?)?$/.test(local)) return new Date(NaN)
  try {
    const minute = local.slice(0, 16)
    return new Date(
      Date.parse(zonedIso(minute, timeZone)) + Date.parse(local + 'Z') - Date.parse(minute + 'Z'),
    )
  } catch {
    return new Date(NaN)
  }
}

export function scheduleEndLocal(value: string | null | undefined, timeZone: string) {
  return value ? toDateTimeLocal(offsetSuffix.test(value) ? value : value + 'Z', timeZone) : ''
}

export function toDateTimeLocal(value: string | undefined, timeZone = 'Asia/Seoul') {
  if (!value) return ''
  const date = scheduleInstant(value, timeZone)
  if (!Number.isFinite(date.getTime())) return ''
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat('en-CA', {
      timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
    })
      .formatToParts(date)
      .map((p) => [p.type, p.value]),
  )
  return parts.year + '-' + parts.month + '-' + parts.day + 'T' + parts.hour + ':' + parts.minute
}

function zonedIso(local: string, zone: string) {
  const wall = Date.parse(local + 'Z')
  let timestamp = wall
  for (let i = 0; i < 3; i++) {
    const instant = new Date(timestamp).toISOString()
    const displayed = toDateTimeLocal(instant, zone)
    if (displayed === local) return instant
    timestamp += wall - Date.parse(displayed + 'Z')
  }
  throw new RangeError('Invalid local time')
}

export function defaultScheduledAt(now = new Date(), zone = 'Asia/Seoul') {
  const next = new Date(now.getTime() + 3600000)
  return toDateTimeLocal(next.toISOString(), zone).slice(0, 14) + '00'
}

export function getDefaultScheduleFormState(
  now = new Date(),
  timezone = 'Asia/Seoul',
): ScheduleFormState {
  return {
    timezone,
    type: 'minutes',
    intervalMinutes: 15,
    hour: '09',
    minute: '00',
    weekdays: new Set(),
    monthDay: '1',
    cronExpression: '',
    scheduledAt: defaultScheduledAt(now, timezone),
  }
}

export function parseTriggerToForm(trigger: AgentTrigger, now = new Date()): ScheduleFormState {
  const base = getDefaultScheduleFormState(now, trigger.timezone)
  const config = trigger.schedule_config ?? {}
  if (trigger.trigger_type === 'one_time') {
    return {
      ...base,
      type: 'one_time',
      scheduledAt: toDateTimeLocal(config.scheduled_at, base.timezone),
    }
  }
  if (trigger.trigger_type === 'interval') {
    return { ...base, intervalMinutes: config.interval_minutes ?? 15 }
  }
  return { ...base, ...parseCron(config.cron_expression ?? '') }
}

export function parseCron(
  cronExpression: string,
): Partial<ScheduleFormState> & { type: ScheduleType } {
  const advanced = { type: 'advanced' as const, cronExpression }
  const parts = cronExpression.trim().split(/\s+/)
  if (parts.length !== 5) return advanced
  const [min, h, dom, month, dow] = parts
  if (!/^\d{1,2}$/.test(min) || +min > 59 || !/^\d{1,2}$/.test(h) || +h > 23 || month !== '*')
    return advanced
  const time = { minute: min.padStart(2, '0'), hour: h.padStart(2, '0'), cronExpression }
  if (dow !== '*') {
    const keys = dow.toLowerCase().split(',')
    const weekdays = keys.map((k) => WEEKDAY_KEYS.findIndex((day) => day === k))
    if (dom !== '*') return advanced
    if (keys.every((k) => /^[0-6]$/.test(k)))
      return { ...time, type: 'weekly', weekdays: new Set(keys.map(Number)) }
    if (weekdays.includes(-1)) return advanced
    return { ...time, type: 'weekly', weekdays: new Set(weekdays) }
  }
  if (dom === '*') return { ...time, type: 'daily' }
  return /^\d{1,2}$/.test(dom) && +dom >= 1 && +dom <= 31
    ? { ...time, type: 'monthly', monthDay: dom }
    : advanced
}

export function cronForForm(form: ScheduleFormState): string | undefined {
  if (form.type === 'minutes' || form.type === 'one_time') return
  if (form.type === 'advanced') return form.cronExpression.trim()
  const original = parseCron(form.cronExpression)
  const time = form.minute + ' ' + form.hour + ' '
  if (form.type === 'weekly') {
    const indices = Array.from(form.weekdays).sort()
    if (!indices.length || indices.some((i) => !WEEKDAY_KEYS[i])) return ''
    const same =
      original.type === 'weekly' &&
      original.weekdays?.size === indices.length &&
      indices.every((i) => original.weekdays?.has(i))
    if (same && original.hour === form.hour && original.minute === form.minute)
      return form.cronExpression
    const days = same
      ? form.cronExpression.trim().split(/\s+/)[4]
      : indices.map((i) => WEEKDAY_KEYS[i]).join(',')
    return time + '* * ' + days
  }
  return time + (form.type === 'monthly' ? form.monthDay : '*') + ' * *'
}

export function buildScheduleRequest(
  form: ScheduleFormState,
  options: ScheduleRequestOptions,
): TriggerCreateRequest {
  const cron = cronForForm(form)
  if (cron === '') throw new RangeError('Choose a weekday or enter a schedule')
  const trigger_type =
    form.type === 'minutes' ? 'interval' : form.type === 'one_time' ? 'one_time' : 'cron'
  const schedule_config =
    trigger_type === 'interval'
      ? { interval_minutes: form.intervalMinutes }
      : trigger_type === 'one_time'
        ? { scheduled_at: zonedIso(form.scheduledAt, form.timezone) }
        : { cron_expression: cron }
  return withCommonOptions(
    {
      name: options.name.trim() || undefined,
      trigger_type,
      schedule_config,
      input_message: options.inputMessage.trim() || options.defaultMessage,
      timezone: form.timezone,
    },
    options,
  )
}

function withCommonOptions(
  req: TriggerCreateRequest,
  options: ScheduleRequestOptions,
): TriggerCreateRequest {
  const trimmedTarget = options.targetConversationId.trim()
  const parsedMaxRuns =
    options.maxRunsLimited && options.maxRuns.trim() ? Number(options.maxRuns) : null
  const parsedFailures =
    options.autoPauseEnabled && options.autoPauseAfterFailures.trim()
      ? Number(options.autoPauseAfterFailures)
      : null
  const stopCondition =
    req.trigger_type === 'one_time'
      ? null
      : (options.stopCondition ?? '').split(/\s+/).filter(Boolean).join(' ') || null
  const stopConditionChanged =
    options.savedStopCondition === undefined || stopCondition !== options.savedStopCondition

  return {
    ...req,
    conversation_policy: options.conversationPolicy,
    target_conversation_id:
      options.conversationPolicy === 'selected_conversation' && trimmedTarget
        ? trimmedTarget
        : null,
    max_runs: parsedMaxRuns && parsedMaxRuns > 0 ? parsedMaxRuns : null,
    end_at: options.endAt ? zonedIso(options.endAt, req.timezone ?? 'Asia/Seoul') : null,
    auto_pause_after_failures: parsedFailures && parsedFailures > 0 ? parsedFailures : null,
    ...(options.approvalPolicy ? { approval_policy: options.approvalPolicy } : {}),
    ...(stopConditionChanged ? { stop_condition: stopCondition } : {}),
  }
}
