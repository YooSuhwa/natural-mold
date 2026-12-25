'use client'

import { useState } from 'react'
import { EyeOffIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { useAgentAccess } from '@/components/agent/agent-access-context'
import { DeleteConfirmDialog } from '@/components/shared/delete-confirm-dialog'
import { Button } from '@/components/ui/button'
import { useUpdateAgent } from '@/lib/hooks/use-agents'

export function HiddenLinksNotice({ agentId }: { agentId: string }) {
  const { canEdit, ownerOnly, links } = useAgentAccess()
  if (links.hiddenCount === 0) return null
  return (
    <Notice
      agentId={agentId}
      count={links.hiddenCount}
      canLetGo={canEdit && ownerOnly.size === 0}
    />
  )
}

function Notice({
  agentId,
  count,
  canLetGo,
}: {
  agentId: string
  count: number
  canLetGo: boolean
}) {
  const t = useTranslations('agent.settings.hiddenLinks')
  const [open, setOpen] = useState(false)
  const update = useUpdateAgent(agentId)

  async function letGo() {
    try {
      await update.mutateAsync({ remove_hidden_links: true })
      setOpen(false)
      toast.success(t('removed'))
    } catch {
      toast.error(t('removeFailed'))
    }
  }

  return (
    <div className="moldy-muted-panel flex flex-wrap items-center justify-between gap-2 px-4 py-2">
      <p className="flex min-w-0 items-center gap-2 text-xs text-muted-foreground">
        <EyeOffIcon className="size-3.5 shrink-0" aria-hidden />
        {t('count', { count })}
      </p>
      {canLetGo ? (
        <Button type="button" size="sm" variant="ghost" onClick={() => setOpen(true)}>
          {t('remove')}
        </Button>
      ) : null}
      <DeleteConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title={t('confirmTitle')}
        description={t('confirmDescription', { count })}
        confirmLabel={t('confirm')}
        isPending={update.isPending}
        onConfirm={() => void letGo()}
      />
    </div>
  )
}
