import { parseCron } from './schedule-form-state'
import type { AgentTrigger } from '@/lib/types'

interface ScheduleSummaryLabels {
  everyNMin: (minutes: number) => string
  atTimeDays: (time: string, days: string) => string
  atTimeDay: (time: string, day: string) => string
  atTimeEveryDay: (time: string) => string
  weekdays: Record<string, string>
}

interface ScheduleCenterLabels {
  interval: (minutes: number) => string
  oneTime: string
  cron: string
}

export function formatTriggerSummary(trigger: AgentTrigger, labels: ScheduleSummaryLabels): string {
  const config = trigger.schedule_config ?? {}
  if (trigger.trigger_type === 'one_time') {
    return config.scheduled_at ?? trigger.name
  }

  if (trigger.trigger_type === 'interval') {
    return labels.everyNMin(config.interval_minutes ?? 10)
  }

  const cron = config.cron_expression ?? ''
  const form = parseCron(cron)
  if (form.type === 'advanced') return cron
  const time = form.hour + ':' + form.minute
  if (form.weekdays) {
    const days = Array.from(form.weekdays)
      .map((index) => labels.weekdays[(index + 1) % 7])
      .join(', ')
    return labels.atTimeDays(time, days)
  }
  if (form.monthDay) return labels.atTimeDay(time, form.monthDay)
  return labels.atTimeEveryDay(time)
}

export function formatScheduleCenterLabel(
  trigger: AgentTrigger,
  labels: ScheduleCenterLabels,
): string {
  if (trigger.trigger_type === 'interval') {
    return labels.interval(trigger.schedule_config.interval_minutes ?? 10)
  }
  if (trigger.trigger_type === 'one_time') {
    return labels.oneTime
  }
  return trigger.schedule_config.cron_expression ?? labels.cron
}

export function getScheduleStatusVariant(
  status: AgentTrigger['status'],
): 'default' | 'secondary' | 'destructive' {
  if (status === 'active') return 'default'
  if (status === 'error') return 'destructive'
  return 'secondary'
}
