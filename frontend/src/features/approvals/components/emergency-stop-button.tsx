'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { OctagonXIcon } from 'lucide-react'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { ApiError } from '@/lib/api/client'
import { useEmergencyStop, useToolStopState } from '@/lib/hooks/use-approvals'
import type { StopScope } from '@/lib/types/approval'
import { StopReasonDialog } from './stop-reason-dialog'

export function EmergencyStopButton({
  scope,
  targetId,
  targetName,
  tenantId,
}: {
  targetId: string
  targetName: string
} & (
  | { scope: 'tool'; tenantId: string }
  | { scope: Exclude<StopScope, 'tool'>; tenantId?: never }
)) {
  const t = useTranslations('emergencyStop')
  const stop = useEmergencyStop()
  const [open, setOpen] = useState(false)
  const tool = useToolStopState(tenantId ?? '', targetId, open && scope === 'tool')
  const stale = stop.error instanceof ApiError && stop.error.code === 'stale_version'
  const unavailable = tool.isError || tool.isFetching || !tool.data || tool.data.active
  const notice = () => {
    if (scope !== 'tool') return null
    if (tool.isFetching) return <p role="status">{t('loading')}</p>
    if (tool.isError || tool.data?.active)
      return (
        <div className="space-y-2">
          <p role={tool.isError ? 'alert' : 'status'}>
            {tool.isError ? t('readFailed') : t('alreadyStopped')}
          </p>
          <Button type="button" variant="outline" onClick={() => void tool.refetch()}>
            {t('reload')}
          </Button>
        </div>
      )
    return stale ? <p role="alert">{t('changed')}</p> : null
  }
  return (
    <>
      <Button
        size="sm"
        variant="outline"
        aria-label={scope === 'tool' ? t('title', { name: targetName }) : undefined}
        onClick={() => {
          stop.reset()
          setOpen(true)
        }}
      >
        <OctagonXIcon className="size-3.5 text-destructive" /> {t('button')}
      </Button>
      <StopReasonDialog
        open={open}
        onOpenChange={setOpen}
        icon={<OctagonXIcon className="size-5" />}
        title={t('title', { name: targetName })}
        description={t(`description.${scope}`)}
        confirmLabel={t('confirm')}
        pending={stop.isPending || (scope === 'tool' && unavailable)}
        notice={notice()}
        onSubmit={(reason) =>
          stop.mutate(
            { scope, id: targetId, reason, version: tool.data?.version },
            {
              onSuccess: () => {
                toast.success(t('stopped'))
                setOpen(false)
              },
              onError: (error) => {
                if (
                  scope === 'tool' &&
                  error instanceof ApiError &&
                  error.code === 'stale_version'
                ) {
                  void tool.refetch()
                  return
                }
                toast.error(t('failed'))
              },
            },
          )
        }
      />
    </>
  )
}
