'use client'

import { useRouter } from 'next/navigation'
import { Button } from '@/components/ui/button'

import { useTranslations } from 'next-intl'
import { ArrowLeftIcon } from 'lucide-react'
import { IconButton } from '@/components/shared/icon-button'

interface ToolbarProps {
  agentId?: string
  agentName: string
  onSave: () => void
  isSaving: boolean
  mode?: 'create' | 'edit'
}

export function Toolbar({ agentId, agentName, onSave, isSaving, mode = 'edit' }: ToolbarProps) {
  const router = useRouter()
  const tc = useTranslations('common')

  return (
    <div className="flex h-12 items-center justify-between border-b bg-background px-3">
      <div className="flex items-center gap-2">
        <IconButton
          label={tc('returnPrevious')}
          variant="ghost"
          size="icon-sm"
          onClick={() => {
            const hasAppHistory =
              document.referrer && new URL(document.referrer).origin === window.location.origin
            if (hasAppHistory) {
              router.back()
            } else if (mode === 'create') {
              router.push('/agents/new')
            } else if (agentId) {
              router.push(`/agents/${agentId}`)
            }
          }}
        >
          <ArrowLeftIcon className="size-4" />
        </IconButton>
        <span className="text-sm font-medium truncate max-w-52">{agentName}</span>
      </div>

      <div className="flex items-center gap-1">
        <Button size="sm" onClick={onSave} disabled={isSaving}>
          {mode === 'create' ? tc('create') : tc('save')}
        </Button>
      </div>
    </div>
  )
}
