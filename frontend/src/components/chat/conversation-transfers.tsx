'use client'

import { useState } from 'react'
import { Share2Icon, DownloadIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { DropdownMenuItem } from '@/components/ui/dropdown-menu'
import { useConversationTransferAccess } from '@/lib/hooks/use-conversation-transfer-access'
import { ExportDialog } from './export-dialog'
import { ShareDialog } from './share-dialog'
import type { ConversationRowActions } from './use-conversation-row-actions'

type Target = { id: string; kind: 'export' | 'share' }
export function useConversationTransfers(active?: string | null) {
  const [target, setTarget] = useState<Target | null>(null)
  const [previous, setPrevious] = useState(active)
  if (previous !== active) {
    setPrevious(active)
    setTarget(null)
  }
  const Dialog = target?.kind === 'share' ? ShareDialog : ExportDialog
  return {
    openShareDialog: (id: string) => setTarget({ kind: 'share', id }),
    openExportDialog: ({ id }: { id: string }) => setTarget({ kind: 'export', id }),
    dialogs:
      target && (active === undefined || target.id === active) ? (
        <Dialog
          key={target.id}
          open
          conversationId={target.id}
          onOpenChange={(open) => {
            if (!open) setTarget(null)
          }}
        />
      ) : null,
  }
}

export interface ConversationTransferProps {
  id: string
  agentId: string
  actions: Pick<ConversationRowActions, 'openExportDialog' | 'openShareDialog'>
}

export function ConversationTransferItems({ id, agentId, actions }: ConversationTransferProps) {
  const t = useTranslations('sidebar.agents.conversationActions')
  const row = useConversationTransferAccess(id, agentId)
  return (
    <>
      <DropdownMenuItem disabled={!row} onClick={() => row && actions.openShareDialog(row.id)}>
        <Share2Icon />
        {t('menu.share')}
      </DropdownMenuItem>
      <DropdownMenuItem disabled={!row} onClick={() => row && actions.openExportDialog(row)}>
        <DownloadIcon />
        {t('menu.export')}
      </DropdownMenuItem>
    </>
  )
}
