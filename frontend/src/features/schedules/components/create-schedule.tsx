'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { agentCan } from '@/lib/authz/permissions'
import { useAgents } from '@/lib/hooks/use-agents'
import { useCreateTrigger } from '@/lib/hooks/use-triggers'
import { DialogShell } from '@/components/shared/dialog-shell'
import { Button } from '@/components/ui/button'
import { ScheduleDialog } from './schedule-dialog'

export function CreateSchedule({ onClose }: { onClose: () => void }) {
  const t = useTranslations('agent.schedule')
  const agents = useAgents()
  const [selected, setSelected] = useState('')
  const create = useCreateTrigger(selected)
  const eligible =
    agents.data?.filter((agent) => agent.identity_mode === 'fixed' && agentCan(agent, 'can_run')) ??
    []
  const current = eligible.find((agent) => agent.id === selected)
  if (current)
    return (
      <ScheduleDialog
        open
        agentId={selected}
        agentName={current.name}
        isPending={create.isPending}
        onOpenChange={(open) => {
          if (!open) onClose()
        }}
        onSubmit={async (payload) => {
          if ('triggerId' in payload) return
          await create.mutateAsync(payload)
          onClose()
        }}
      />
    )
  return (
    <DialogShell
      open
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      size="md"
    >
      <DialogShell.Header title={t('chooseAgent')} description={t('eligible')} />
      <DialogShell.Body>
        {agents.isLoading ? (
          <p role="status">{t('checking')}</p>
        ) : agents.isError ? (
          <Button onClick={() => void agents.refetch()}>{t('retry')}</Button>
        ) : eligible.length ? (
          eligible.map((agent) => (
            <Button
              key={agent.id}
              variant="outline"
              className="w-full justify-start"
              onClick={() => setSelected(agent.id)}
            >
              <span className="truncate">{agent.name}</span>
            </Button>
          ))
        ) : (
          <p>{t('noEligible')}</p>
        )}
      </DialogShell.Body>
    </DialogShell>
  )
}
