import { useCallback } from 'react'
import { useFormatter, useTranslations } from 'next-intl'
import type { AgentTrigger } from '@/lib/types'
import { formatTriggerSummary } from './cron-labels'
import { scheduleInstant } from './schedule-form-state'

export function useScheduleSummary() {
  const t = useTranslations('agent.schedule')
  const format = useFormatter()
  return useCallback(
    (trigger: AgentTrigger) => {
      const scheduled = trigger.schedule_config.scheduled_at
      const timeZone = trigger.timezone || 'Asia/Seoul'
      const label =
        trigger.trigger_type === 'one_time' && scheduled
          ? format.dateTime(scheduleInstant(scheduled, timeZone), {
              dateStyle: 'medium',
              timeStyle: 'short',
              timeZone,
            })
          : formatTriggerSummary(trigger, {
              everyNMin: (mins) => t('everyNMin', { mins }),
              atTimeDays: (time, days) => t('atTimeDays', { time, days }),
              atTimeDay: (time, day) => t('atTimeDay', { time, day }),
              atTimeEveryDay: (time) => t('atTimeEveryDay', { time }),
              weekdays: ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat']
                .map((key) => t(`weekdays.${key}`))
                .reduce<
                  Record<string, string>
                >((days, label, index) => ({ ...days, [index]: label }), {}),
            })
      return label + ' · ' + timeZone
    },
    [format, t],
  )
}
