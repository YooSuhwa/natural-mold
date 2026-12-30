'use client'

import { useState, useEffect, useCallback, useId, useMemo } from 'react'
import {
  CalendarIcon,
  CheckIcon,
  ChevronsUpDownIcon,
  ClockIcon,
  SearchIcon,
  SettingsIcon,
} from 'lucide-react'
import { useTranslations, useFormatter } from 'next-intl'
import { useSchedulePreview } from '@/lib/hooks/use-schedule-preview'
import { ApiError } from '@/lib/api/client'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { useConversations } from '@/lib/hooks/use-conversations'
import { cn } from '@/lib/utils'
import {
  Select,
  SelectTrigger,
  SelectValue,
  SelectContent,
  SelectItem,
} from '@/components/ui/select'
import type { AgentTrigger, Conversation, TriggerCreateRequest } from '@/lib/types'
import {
  DEFAULT_AUTO_PAUSE_AFTER_FAILURES,
  INTERVAL_OPTIONS,
  STOP_CONDITION_MAX_LENGTH,
  WEEKDAY_CRON,
  WEEKDAY_KEYS,
  buildScheduleRequest,
  cronForForm,
  scheduleEndLocal,
  parseCron,
  getDefaultScheduleFormState,
  parseTriggerToForm,
  type ApprovalPolicy,
  type ConversationPolicy,
  type ScheduleType,
} from '@/features/schedules/lib/schedule-form-state'

const APPROVAL_POLICIES: readonly ApprovalPolicy[] = ['inbox', 'blocked']

interface ScheduleFormProps {
  agentId?: string
  trigger?: AgentTrigger | null
  onSubmit: (data: TriggerCreateRequest) => void | Promise<void>
  onCancel: () => void
  isPending?: boolean
  isEdit?: boolean
}

const TYPE_ICONS: Record<ScheduleType, typeof ClockIcon> = {
  minutes: ClockIcon,
  one_time: CalendarIcon,
  daily: CalendarIcon,
  weekly: CalendarIcon,
  monthly: CalendarIcon,
  advanced: SettingsIcon,
}

function conversationPolicyLabel(
  t: ReturnType<typeof useTranslations<'agent.schedule'>>,
  policy: ConversationPolicy,
) {
  if (policy === 'new_per_run') return t('resultStorage.newPerRun')
  if (policy === 'selected_conversation') return t('resultStorage.selectedConversation')
  return t('resultStorage.scheduleThread')
}

function formatConversationDate(value: string) {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value.slice(0, 10)
  return new Intl.DateTimeFormat('ko-KR', {
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  }).format(date)
}

interface ConversationComboboxProps {
  conversations: Conversation[]
  value: string
  onChange: (value: string) => void
  placeholder: string
  emptyLabel: string
  untitledLabel: string
  label: string
}

function ConversationCombobox({
  conversations,
  value,
  onChange,
  placeholder,
  emptyLabel,
  untitledLabel,
  label,
}: ConversationComboboxProps) {
  const t = useTranslations('agent.schedule')
  const listboxId = useId()
  const [open, setOpen] = useState(false)
  const [search, setSearch] = useState('')

  const selected = useMemo(
    () => conversations.find((conversation) => conversation.id === value),
    [conversations, value],
  )

  const filteredConversations = useMemo(() => {
    const query = search.trim().toLocaleLowerCase()
    if (!query) return conversations
    return conversations.filter((conversation) =>
      (conversation.title || untitledLabel).toLocaleLowerCase().includes(query),
    )
  }, [conversations, search, untitledLabel])

  return (
    <div className="relative mt-2">
      <button
        type="button"
        role="combobox"
        aria-expanded={open}
        aria-controls={listboxId}
        aria-label={label}
        onClick={() => setOpen((value) => !value)}
        className="flex h-10 w-full items-center justify-between rounded-md border bg-background px-3 text-left text-sm transition-colors hover:bg-muted"
      >
        <span className={cn('min-w-0 truncate', !selected && 'text-muted-foreground')}>
          {selected ? selected.title || untitledLabel : placeholder}
        </span>
        <ChevronsUpDownIcon className="ml-2 size-4 shrink-0 text-muted-foreground" />
      </button>

      {open ? (
        <div className="moldy-popover absolute left-0 right-0 top-full z-20 mt-1 overflow-hidden">
          <div className="flex items-center gap-2 border-b px-2.5 py-2">
            <SearchIcon className="size-3.5 shrink-0 text-muted-foreground" />
            <input
              aria-label={placeholder}
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              placeholder={placeholder}
              className="h-7 min-w-0 flex-1 bg-transparent text-sm outline-hidden placeholder:text-muted-foreground"
            />
          </div>
          <div id={listboxId} role="listbox" className="max-h-44 overflow-y-auto p-1">
            {filteredConversations.length > 0 ? (
              filteredConversations.map((conversation) => {
                const title = conversation.title || untitledLabel
                const selectedItem = conversation.id === value
                return (
                  <button
                    key={conversation.id}
                    type="button"
                    role="option"
                    aria-selected={selectedItem}
                    onClick={() => {
                      onChange(conversation.id)
                      setOpen(false)
                      setSearch('')
                    }}
                    className={cn(
                      'flex w-full min-w-0 items-center gap-2 rounded-md px-2.5 py-2 text-left text-sm transition-colors hover:bg-muted',
                      selectedItem && 'bg-primary/10 text-foreground',
                    )}
                  >
                    <span className="min-w-0 flex-1">
                      <span className="block truncate font-medium">{title}</span>
                      <span className="block truncate text-caption text-muted-foreground">
                        {conversation.unread_count > 0
                          ? t('unreadCount', { count: conversation.unread_count })
                          : formatConversationDate(conversation.last_activity_at)}
                      </span>
                    </span>
                    <CheckIcon
                      className={cn('size-4 shrink-0', selectedItem ? 'opacity-100' : 'opacity-0')}
                    />
                  </button>
                )
              })
            ) : (
              <div className="px-2.5 py-3 text-sm text-muted-foreground">{emptyLabel}</div>
            )}
          </div>
        </div>
      ) : null}
    </div>
  )
}

export function ScheduleForm({
  agentId,
  trigger,
  onSubmit,
  onCancel,
  isPending,
  isEdit,
}: ScheduleFormProps) {
  const t = useTranslations('agent.schedule')
  const approvalPolicyLabelId = useId()
  const stopConditionId = useId()
  const conversationsAgentId = agentId ?? trigger?.agent_id ?? ''
  const { data: conversations = [] } = useConversations(conversationsAgentId)

  const [form, setForm] = useState(getDefaultScheduleFormState)
  const [scheduleName, setScheduleName] = useState('')
  const [inputMessage, setInputMessage] = useState('')
  const [conversationPolicy, setConversationPolicy] =
    useState<ConversationPolicy>('schedule_thread')
  const [targetConversationId, setTargetConversationId] = useState('')
  const [maxRuns, setMaxRuns] = useState('')
  const [endAt, setEndAt] = useState('')
  const [autoPauseAfterFailures, setAutoPauseAfterFailures] = useState(
    DEFAULT_AUTO_PAUSE_AFTER_FAILURES,
  )
  const [maxRunsLimited, setMaxRunsLimited] = useState(false)
  const [autoPauseEnabled, setAutoPauseEnabled] = useState(true)
  const [approvalPolicy, setApprovalPolicy] = useState<ApprovalPolicy>('inbox')
  const [stopCondition, setStopCondition] = useState('')

  const typeOptions: { value: ScheduleType; label: string; icon: typeof ClockIcon }[] = [
    { value: 'minutes', label: t('types.minutes'), icon: TYPE_ICONS.minutes },
    { value: 'one_time', label: t('types.oneTime'), icon: TYPE_ICONS.one_time },
    { value: 'daily', label: t('types.daily'), icon: TYPE_ICONS.daily },
    { value: 'weekly', label: t('types.weekly'), icon: TYPE_ICONS.weekly },
    { value: 'monthly', label: t('types.monthly'), icon: TYPE_ICONS.monthly },
    { value: 'advanced', label: t('types.advanced'), icon: TYPE_ICONS.advanced },
  ]

  /* eslint-disable react-hooks/set-state-in-effect -- reset form when trigger changes */
  useEffect(() => {
    if (trigger) {
      const parsed = parseTriggerToForm(trigger)
      setForm(parsed)
      setScheduleName(trigger.name)
      setInputMessage(trigger.input_message)
      setConversationPolicy(
        trigger.conversation_policy === 'new_per_run' ||
          trigger.conversation_policy === 'selected_conversation'
          ? trigger.conversation_policy
          : 'schedule_thread',
      )
      setTargetConversationId(trigger.target_conversation_id ?? '')
      setMaxRuns(trigger.max_runs ? String(trigger.max_runs) : '')
      setEndAt(scheduleEndLocal(trigger.end_at, trigger.timezone))
      setAutoPauseAfterFailures(
        trigger.auto_pause_after_failures ? String(trigger.auto_pause_after_failures) : '',
      )
      setMaxRunsLimited(!!trigger.max_runs)
      setAutoPauseEnabled(!!trigger.auto_pause_after_failures)
      setApprovalPolicy(trigger.approval_policy === 'blocked' ? 'blocked' : 'inbox')
      setStopCondition(trigger.stop_condition ?? '')
    } else {
      setForm(getDefaultScheduleFormState())
      setScheduleName('')
      setInputMessage('')
      setConversationPolicy('schedule_thread')
      setTargetConversationId('')
      setMaxRuns('')
      setEndAt('')
      setAutoPauseAfterFailures(DEFAULT_AUTO_PAUSE_AFTER_FAILURES)
      setMaxRunsLimited(false)
      setAutoPauseEnabled(true)
      setApprovalPolicy('inbox')
      setStopCondition('')
    }
  }, [trigger])
  /* eslint-enable react-hooks/set-state-in-effect */

  const toggleWeekday = useCallback((day: number) => {
    setForm((prev) => {
      const next = new Set(prev.weekdays)
      if (next.has(day)) next.delete(day)
      else next.add(day)
      return { ...prev, weekdays: next }
    })
  }, [])

  const format = useFormatter()
  const [issue, setIssue] = useState('')
  const [confirmed, setConfirmed] = useState('')
  const cron = cronForForm(form)
  const original = trigger?.schedule_config.cron_expression ?? ''
  const numeric = parseCron(original).type === 'weekly' && / [0-6](,[0-6])*$/.test(original.trim())
  const changedDays = numeric && original.trim().split(/\s+/)[4] !== cron?.trim().split(/\s+/)[4]
  const preview = useSchedulePreview(form.timezone, cron)
  const compareDays = changedDays && Boolean(cron)
  const prior = useSchedulePreview(form.timezone, compareDays ? original : '')
  const previewError = compareDays && prior.isError ? prior : preview
  const needsPreview = Boolean(cron) || form.type === 'minutes'
  const minimum = preview.data?.minimum_minutes ?? 0
  const intervals = Array.from(
    new Set([...INTERVAL_OPTIONS, ...(minimum ? [minimum] : []), form.intervalMinutes]),
  )
    .filter((n) => n >= minimum)
    .sort((a, b) => a - b)
  const selectedMinutes = trigger ? form.intervalMinutes : Math.max(form.intervalMinutes, minimum)
  function nextRuns(values: string[]) {
    return (
      <ol className="mt-1 space-y-1 tabular-nums">
        {values.map((value) => (
          <li key={value}>
            {format.dateTime(new Date(value), {
              timeZone: form.timezone,
              weekday: 'short',
              year: 'numeric',
              month: 'short',
              day: 'numeric',
            })}
            <span className={compareDays ? 'block text-muted-foreground' : 'ml-1'}>
              {format.dateTime(new Date(value), {
                timeZone: form.timezone,
                hour: '2-digit',
                minute: '2-digit',
                hourCycle: 'h23',
              })}
            </span>
          </li>
        ))}
      </ol>
    )
  }

  function buildRequest(): TriggerCreateRequest {
    return buildScheduleRequest(
      { ...form, intervalMinutes: selectedMinutes },
      {
        defaultMessage: t('defaultMessage'),
        name: scheduleName,
        inputMessage,
        conversationPolicy,
        targetConversationId,
        maxRuns,
        endAt,
        autoPauseAfterFailures,
        maxRunsLimited,
        autoPauseEnabled,
        approvalPolicy,
        stopCondition,
        savedStopCondition: trigger ? (trigger.stop_condition ?? null) : undefined,
      },
    )
  }

  function explain(error: unknown) {
    if (error instanceof ApiError) {
      if (error.code === 'AGENT_IDENTITY_REQUIRES_FIXED') return t('eligible')
      if ([403, 404].includes(error.status)) return t('denied')
      if (error.code === 'SCHEDULE_TOO_FREQUENT') return t('tooFrequent')
      if (error.code === 'SCHEDULE_LIMIT_REACHED') return t('limitReached')
      if (error.status === 422 || error.status === 400) return t('invalid')
    }
    return t('failed')
  }
  async function handleSubmit() {
    if (!canSubmit || isPending) return
    setIssue('')
    try {
      await onSubmit(buildRequest())
    } catch (error) {
      setIssue(error instanceof RangeError ? t('invalid') : explain(error))
    }
  }

  const validTime =
    /^\d{1,2}$/.test(form.hour) &&
    +form.hour <= 23 &&
    /^\d{1,2}$/.test(form.minute) &&
    +form.minute <= 59
  const canSubmit =
    (!changedDays || confirmed === JSON.stringify([form.type, cron])) &&
    (form.type !== 'minutes' ||
      (Number.isInteger(selectedMinutes) && selectedMinutes >= minimum)) &&
    (form.type !== 'monthly' ||
      (+form.monthDay >= 1 && +form.monthDay <= 31 && Number.isInteger(+form.monthDay))) &&
    (!['monthly', 'weekly', 'daily'].includes(form.type) || validTime) &&
    (form.type !== 'weekly' || form.weekdays.size > 0) &&
    (!compareDays || (!prior.isError && !!prior.data)) &&
    (!needsPreview || (!preview.isError && !!preview.data)) &&
    (!maxRunsLimited || (+maxRuns > 0 && Number.isInteger(+maxRuns))) &&
    (!autoPauseEnabled ||
      (+autoPauseAfterFailures > 0 && Number.isInteger(+autoPauseAfterFailures))) &&
    (form.type !== 'advanced' || form.cronExpression.trim().length > 0) &&
    (form.type !== 'one_time' || form.scheduledAt.trim().length > 0) &&
    (conversationPolicy !== 'selected_conversation' || targetConversationId.trim().length > 0)

  return (
    <div className="flex h-full min-h-0 min-w-0 flex-1 flex-col">
      <div className="grid min-h-0 grid-cols-1 gap-5 overflow-y-auto px-3 py-4 sm:px-6 sm:py-5 lg:grid-cols-[minmax(0,0.9fr)_minmax(0,1.1fr)]">
        <section className="space-y-4">
          <div className="space-y-1.5">
            <label className="text-xs font-medium">{t('labels.name')}</label>
            <Input
              aria-label={t('labels.name')}
              value={scheduleName}
              onChange={(e) => setScheduleName(e.target.value)}
              placeholder={t('placeholders.name')}
            />
          </div>

          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-2">
            {typeOptions.map(({ value, label, icon: Icon }) => (
              <button
                key={value}
                aria-pressed={form.type === value}
                type="button"
                onClick={() => setForm((prev) => ({ ...prev, type: value }))}
                className={`flex min-h-16 flex-col items-center justify-center gap-1.5 rounded-lg border px-2 py-2.5 text-xs transition-colors ${
                  form.type === value
                    ? 'border-primary bg-primary/10 text-foreground'
                    : 'border-border bg-background text-muted-foreground hover:bg-muted'
                }`}
              >
                <Icon className="size-4" />
                {label}
              </button>
            ))}
          </div>

          <div className="rounded-lg border bg-muted/30 p-3">
            {form.type === 'minutes' && (
              <div className="flex items-center gap-2">
                <span className="text-sm">{t('labels.every')}</span>
                <Select
                  value={String(selectedMinutes)}
                  onValueChange={(v) =>
                    setForm((prev) => ({ ...prev, intervalMinutes: Number(v) }))
                  }
                >
                  <SelectTrigger
                    aria-label={t('labels.intervalMinutes')}
                    className="w-20 bg-background"
                  >
                    <SelectValue>{selectedMinutes}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    {intervals.map((m) => (
                      <SelectItem key={m} value={String(m)}>
                        {m}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
                <span className="text-sm">{t('labels.minutes')}</span>
              </div>
            )}

            {form.type === 'one_time' && (
              <div className="space-y-1.5">
                <label className="text-xs font-medium">{t('labels.scheduledAt')}</label>
                <Input
                  type="datetime-local"
                  aria-label={t('labels.scheduledAt')}
                  value={form.scheduledAt}
                  onChange={(e) =>
                    setForm((prev) => ({
                      ...prev,
                      scheduledAt: e.target.value,
                    }))
                  }
                  className="bg-background"
                />
              </div>
            )}

            {(form.type === 'daily' || form.type === 'weekly' || form.type === 'monthly') && (
              <div className="space-y-3">
                {form.type === 'weekly' && (
                  <div className="space-y-1.5">
                    <label className="text-xs font-medium">{t('labels.days')}</label>
                    <div className="flex flex-wrap gap-1">
                      {WEEKDAY_KEYS.map((key, i) => (
                        <button
                          key={key}
                          type="button"
                          aria-pressed={form.weekdays.has(WEEKDAY_CRON[i])}
                          onClick={() => toggleWeekday(WEEKDAY_CRON[i])}
                          className={`rounded-md px-2 py-1 text-xs transition-colors ${
                            form.weekdays.has(WEEKDAY_CRON[i])
                              ? 'bg-primary text-primary-foreground'
                              : 'bg-background text-muted-foreground ring-1 ring-border hover:bg-muted'
                          }`}
                        >
                          {t(`weekdays.${key}`)}
                        </button>
                      ))}
                    </div>
                  </div>
                )}

                {form.type === 'monthly' && (
                  <div className="space-y-1.5">
                    <label className="text-xs font-medium">{t('labels.dayOfMonth')}</label>
                    <Input
                      type="number"
                      min={1}
                      max={31}
                      aria-label={t('labels.dayOfMonth')}
                      value={form.monthDay}
                      onChange={(e) => setForm((prev) => ({ ...prev, monthDay: e.target.value }))}
                      className="w-20 bg-background"
                    />
                  </div>
                )}

                <div className="space-y-1.5">
                  <label className="text-xs font-medium">{t('labels.time')}</label>
                  <div className="flex items-center gap-1">
                    <Input
                      type="number"
                      min={0}
                      max={23}
                      aria-label={t('labels.hour')}
                      value={form.hour}
                      onChange={(e) =>
                        setForm((prev) => ({
                          ...prev,
                          hour: e.target.value,
                        }))
                      }
                      className="w-16 bg-background text-center"
                    />
                    <span className="text-sm font-medium">:</span>
                    <Input
                      type="number"
                      min={0}
                      max={59}
                      aria-label={t('labels.minute')}
                      value={form.minute}
                      onChange={(e) =>
                        setForm((prev) => ({
                          ...prev,
                          minute: e.target.value,
                        }))
                      }
                      className="w-16 bg-background text-center"
                    />
                  </div>
                </div>
              </div>
            )}

            {form.type === 'advanced' && (
              <div className="space-y-1.5">
                <label className="text-xs font-medium">{t('labels.cron')}</label>
                <Input
                  aria-label={t('labels.cron')}
                  value={form.cronExpression}
                  onChange={(e) => setForm((prev) => ({ ...prev, cronExpression: e.target.value }))}
                  placeholder={t('placeholders.cron')}
                  className="bg-background font-mono text-sm"
                />
                <p className="text-caption text-muted-foreground">{t('cronFormat')}</p>
              </div>
            )}
          </div>
          <div className="space-y-2 text-sm">
            <p>{t('zone', { zone: form.timezone })}</p>
            {form.type === 'minutes' && minimum > 0 && !preview.isError && (
              <p>{t('minimum', { minutes: minimum })}</p>
            )}
            {form.type === 'weekly' && !form.weekdays.size && <p>{t('selectDay')}</p>}
            {numeric && <p>{t('legacy', { expression: original })}</p>}
            {cron && preview.data && !preview.isError && (
              <div role="status">
                <p>{t('preview')}</p>
                {compareDays ? (
                  <div className="grid gap-3 sm:grid-cols-2">
                    <div>
                      <p className="font-medium">{t('beforeChange')}</p>
                      {prior.data && !prior.isError && nextRuns(prior.data.next_runs)}
                    </div>
                    <div>
                      <p className="font-medium">{t('afterChange')}</p>
                      {nextRuns(preview.data.next_runs)}
                    </div>
                  </div>
                ) : (
                  nextRuns(preview.data.next_runs)
                )}
              </div>
            )}
            {changedDays && (
              <label className="flex items-start gap-2">
                <input
                  type="checkbox"
                  aria-label={t('confirmDay')}
                  checked={confirmed === JSON.stringify([form.type, cron])}
                  onChange={(e) =>
                    setConfirmed(e.target.checked ? JSON.stringify([form.type, cron]) : '')
                  }
                />
                {t('confirmDay')}
              </label>
            )}
          </div>
        </section>

        <section className="space-y-4">
          <div className="space-y-1.5">
            <label className="text-xs font-medium">{t('labels.prompt')}</label>
            <Textarea
              aria-label={t('labels.prompt')}
              value={inputMessage}
              onChange={(e) => setInputMessage(e.target.value)}
              placeholder={t('placeholders.prompt')}
              rows={5}
            />
            <p className="text-caption text-muted-foreground">{t('promptDefault')}</p>
          </div>

          {form.type !== 'one_time' ? (
            <div className="space-y-1.5">
              <label className="text-xs font-medium" htmlFor={stopConditionId}>
                {t('labels.stopCondition')}
              </label>
              <Textarea
                id={stopConditionId}
                aria-describedby={`${stopConditionId}-hint`}
                value={stopCondition}
                onChange={(e) => setStopCondition(e.target.value)}
                placeholder={t('placeholders.stopCondition')}
                maxLength={STOP_CONDITION_MAX_LENGTH}
                rows={2}
              />
              <p
                id={`${stopConditionId}-hint`}
                className="text-caption break-keep text-muted-foreground"
              >
                {t('stopCondition.hint', { max: STOP_CONDITION_MAX_LENGTH })}
              </p>
            </div>
          ) : null}

          <div className="rounded-lg border bg-muted/40 p-3 text-xs text-muted-foreground">
            <div className="font-medium text-foreground">{t('resultStorage.title')}</div>
            <p className="mt-1">{t('resultStorage.description')}</p>
            <div className="mt-3 grid grid-cols-1 gap-1.5">
              {(['schedule_thread', 'new_per_run', 'selected_conversation'] as const).map(
                (policy) => (
                  <button
                    key={policy}
                    type="button"
                    aria-pressed={conversationPolicy === policy}
                    onClick={() => setConversationPolicy(policy)}
                    className={`rounded-md border px-2.5 py-2 text-left text-xs transition-colors ${
                      conversationPolicy === policy
                        ? 'border-primary bg-primary/10 text-foreground'
                        : 'border-border bg-background text-muted-foreground hover:bg-muted'
                    }`}
                  >
                    {conversationPolicyLabel(t, policy)}
                  </button>
                ),
              )}
            </div>
            {conversationPolicy === 'selected_conversation' ? (
              conversations.length > 0 ? (
                <ConversationCombobox
                  conversations={conversations}
                  value={targetConversationId}
                  onChange={setTargetConversationId}
                  placeholder={t('placeholders.conversation')}
                  emptyLabel={t('resultStorage.noConversations')}
                  untitledLabel={t('resultStorage.untitledConversation')}
                  label={t('labels.conversation')}
                />
              ) : (
                <div className="mt-2 rounded-md border bg-background px-2.5 py-2 text-xs text-muted-foreground">
                  {t('resultStorage.noConversations')}
                </div>
              )
            ) : null}
          </div>

          <div className="grid grid-cols-1 gap-2 rounded-lg border bg-background p-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <label className="text-xs font-medium">{t('labels.maxRuns')}</label>
                <Button
                  type="button"
                  variant={maxRunsLimited ? 'outline' : 'secondary'}
                  size="xs"
                  aria-label={
                    maxRunsLimited ? t('limits.maxRunsUnlimited') : t('limits.maxRunsLimited')
                  }
                  onClick={() => setMaxRunsLimited((value) => !value)}
                >
                  {maxRunsLimited ? t('limits.limited') : t('limits.unlimited')}
                </Button>
              </div>
              {maxRunsLimited ? (
                <Input
                  aria-label={t('labels.maxRunsValue')}
                  type="number"
                  min={1}
                  value={maxRuns}
                  onChange={(e) => setMaxRuns(e.target.value)}
                  placeholder="10"
                />
              ) : (
                <div className="flex h-8 items-center rounded-lg border bg-muted/30 px-2.5 text-sm text-muted-foreground">
                  {t('limits.unlimited')}
                </div>
              )}
            </div>
            <div className="space-y-1.5">
              <div className="flex items-center justify-between gap-2">
                <label className="text-xs font-medium">{t('labels.autoPause')}</label>
                <Button
                  type="button"
                  variant={autoPauseEnabled ? 'outline' : 'secondary'}
                  size="xs"
                  aria-label={
                    autoPauseEnabled ? t('limits.autoPauseDisabled') : t('limits.autoPauseEnabled')
                  }
                  onClick={() => setAutoPauseEnabled((value) => !value)}
                >
                  {autoPauseEnabled ? t('limits.enabled') : t('limits.disabled')}
                </Button>
              </div>
              {autoPauseEnabled ? (
                <Input
                  aria-label={t('labels.autoPauseValue')}
                  type="number"
                  min={1}
                  value={autoPauseAfterFailures}
                  onChange={(e) => setAutoPauseAfterFailures(e.target.value)}
                  placeholder="3"
                />
              ) : (
                <div className="flex h-8 items-center rounded-lg border bg-muted/30 px-2.5 text-sm text-muted-foreground">
                  {t('limits.disabled')}
                </div>
              )}
            </div>
            <div className="space-y-1.5 sm:col-span-2">
              <label className="text-xs font-medium">{t('labels.endAt')}</label>
              <Input
                type="datetime-local"
                aria-label={t('labels.endAt')}
                value={endAt}
                onChange={(e) => setEndAt(e.target.value)}
              />
            </div>
            <div className="space-y-1.5 sm:col-span-2">
              <span className="text-xs font-medium" id={approvalPolicyLabelId}>
                {t('labels.approvalPolicy')}
              </span>
              <div
                className="flex flex-wrap gap-2"
                role="group"
                aria-labelledby={approvalPolicyLabelId}
              >
                {APPROVAL_POLICIES.map((policy) => (
                  <Button
                    key={policy}
                    type="button"
                    size="xs"
                    variant={approvalPolicy === policy ? 'default' : 'outline'}
                    aria-pressed={approvalPolicy === policy}
                    onClick={() => setApprovalPolicy(policy)}
                  >
                    {t(
                      policy === 'inbox'
                        ? 'labels.approvalPolicyInbox'
                        : 'labels.approvalPolicyBlocked',
                    )}
                  </Button>
                ))}
              </div>
              <p className="text-xs text-muted-foreground">{t('labels.approvalPolicyHint')}</p>
            </div>
          </div>
        </section>
      </div>

      {(issue ||
        (previewError.isError && needsPreview) ||
        (form.type === 'minutes' && selectedMinutes < minimum)) && (
        <div role="alert" className="flex items-center gap-2 px-6 py-2 text-sm text-destructive">
          {issue || (previewError.isError ? explain(previewError.error) : t('tooFrequent'))}
          {previewError.isError && (
            <Button
              type="button"
              disabled={previewError.isFetching}
              variant="outline"
              onClick={() => void previewError.refetch()}
            >
              {t('retry')}
            </Button>
          )}
        </div>
      )}
      <div className="flex shrink-0 flex-wrap justify-end gap-2 border-t bg-background/95 px-3 sm:px-6 py-4">
        <Button variant="outline" disabled={isPending} onClick={onCancel}>
          {t('cancel')}
        </Button>
        <Button onClick={handleSubmit} disabled={!canSubmit || isPending}>
          {isEdit ? t('update') : t('create')}
        </Button>
      </div>
    </div>
  )
}
