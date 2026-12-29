import { useState } from 'react'
import Link from 'next/link'
import {
  ExternalLinkIcon,
  Trash2Icon,
  PlayIcon,
  PauseIcon,
  PlusIcon,
  PencilIcon,
} from 'lucide-react'
import { useTranslations, useFormatter } from 'next-intl'
import { useTriggers, useCreateTrigger, useUpdateTrigger } from '@/lib/hooks/use-triggers'
import { Badge } from '@/components/ui/badge'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { useScheduleSummary } from '@/features/schedules/lib/use-schedule-summary'
import { scheduleInstant } from '@/features/schedules/lib/schedule-form-state'
import { ScheduleDialog } from '@/features/schedules/components/schedule-dialog'
import { getScheduleStatusVariant } from '@/features/schedules/lib/cron-labels'
import { ScheduleStopCondition } from '@/features/schedules/components/stop-condition'
import { TriggerStopReason } from '@/features/schedules/components/trigger-stop-reason'
import { useAgentAccess } from '@/components/agent/agent-access-context'
import type { AgentTrigger } from '@/lib/types'

interface TriggersTabProps {
  agentId: string
  onRequestDelete: (target: { id: string; description: string }) => void
}

export function TriggersTab({ agentId, onRequestDelete }: TriggersTabProps) {
  const t = useTranslations('agent.settings')
  const legacyPrompt = useTranslations('agent.schedule')('legacyPrompt')
  const format = useFormatter()
  const { data: triggers } = useTriggers(agentId)
  const createTrigger = useCreateTrigger(agentId)
  const updateTrigger = useUpdateTrigger(agentId)
  const { canRun } = useAgentAccess()

  const [showForm, setShowForm] = useState(false)
  const [editingTrigger, setEditingTrigger] = useState<AgentTrigger | null>(null)

  function statusLabel(status: string) {
    if (status === 'active') return t('trigger.active')
    if (status === 'paused') return t('trigger.paused')
    if (status === 'completed') return t('trigger.completed')
    return t('trigger.error')
  }

  const scheduleSummary = useScheduleSummary()

  return (
    <div className="space-y-3">
      {triggers && triggers.length > 0 ? (
        <div className="space-y-2">
          {triggers.map((trigger) => (
            <Card key={trigger.id}>
              <CardContent className="flex items-center justify-between py-3">
                <div className="space-y-1">
                  <div className="flex items-center gap-2">
                    <Badge variant={getScheduleStatusVariant(trigger.status)}>
                      {statusLabel(trigger.status)}
                    </Badge>
                    <span className="font-medium text-sm">{trigger.name}</span>
                    <span className={'text-sm'}>{scheduleSummary(trigger)}</span>
                  </div>
                  <p className="text-xs text-muted-foreground truncate max-w-md">
                    &quot;
                    {trigger.input_message === 'Cron trigger fired.' && (
                      <span className="block">{legacyPrompt}</span>
                    )}
                    {trigger.input_message}
                    &quot;
                  </p>
                  <ScheduleStopCondition trigger={trigger} />
                  <TriggerStopReason lastError={trigger.last_error} />
                  <div className="flex gap-3 text-xs text-muted-foreground">
                    {trigger.schedule_conversation_id ? (
                      <Link
                        href={`/agents/${agentId}/conversations/${trigger.schedule_conversation_id}`}
                        className="inline-flex items-center gap-1 text-primary-strong-text hover:underline"
                      >
                        {trigger.schedule_conversation_title ?? t('trigger.resultConversation')}
                        <ExternalLinkIcon className="size-3" />
                        {(trigger.schedule_conversation_unread_count ?? 0) > 0 ? (
                          <Badge variant="secondary">
                            {trigger.schedule_conversation_unread_count}
                          </Badge>
                        ) : null}
                      </Link>
                    ) : (
                      <span>{t('trigger.resultPending')}</span>
                    )}
                    {trigger.last_run_at && (
                      <span>
                        {t('trigger.lastRun', {
                          date: format.dateTime(scheduleInstant(trigger.last_run_at, 'UTC'), {
                            timeZone: trigger.timezone,
                            dateStyle: 'medium',
                            timeStyle: 'short',
                          }),
                        })}
                      </span>
                    )}
                    <span>{t('trigger.runCount', { count: trigger.run_count })}</span>
                  </div>
                </div>
                <div className="flex items-center gap-1">
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label={
                      trigger.status === 'active' ? t('trigger.pause') : t('trigger.resume')
                    }
                    onClick={() =>
                      updateTrigger.mutate({
                        triggerId: trigger.id,
                        data: {
                          status: trigger.status === 'active' ? 'paused' : 'active',
                        },
                      })
                    }
                  >
                    {trigger.status === 'active' ? (
                      <PauseIcon className="size-4" />
                    ) : (
                      <PlayIcon className="size-4" />
                    )}
                  </Button>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label={t('trigger.edit')}
                    onClick={() => setEditingTrigger(trigger)}
                  >
                    <PencilIcon className="size-4" />
                  </Button>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    aria-label={t('trigger.delete')}
                    onClick={() =>
                      onRequestDelete({
                        id: trigger.id,
                        description: `${trigger.name} · ${scheduleSummary(trigger)}`,
                      })
                    }
                  >
                    <Trash2Icon className="size-4 text-muted-foreground" />
                  </Button>
                </div>
              </CardContent>
            </Card>
          ))}
        </div>
      ) : null}

      {canRun ? (
        <Button
          variant="outline"
          size="sm"
          data-testid="trigger-add-button"
          onClick={() => setShowForm(true)}
        >
          <PlusIcon className="size-4" />
          {t('trigger.addNew')}
        </Button>
      ) : null}
      <ScheduleDialog
        open={showForm || !!editingTrigger}
        onOpenChange={(open) => {
          if (!open) {
            setShowForm(false)
            setEditingTrigger(null)
          }
        }}
        agentId={agentId}
        trigger={editingTrigger}
        isPending={createTrigger.isPending || updateTrigger.isPending}
        onSubmit={async (payload) => {
          if ('triggerId' in payload) {
            await updateTrigger.mutateAsync({ triggerId: payload.triggerId, data: payload.data })
            setEditingTrigger(null)
          } else {
            await createTrigger.mutateAsync(payload)
            setShowForm(false)
          }
        }}
      />
    </div>
  )
}
