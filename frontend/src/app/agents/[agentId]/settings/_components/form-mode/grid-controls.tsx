'use client'

import type { ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { LockIcon, PlusIcon, Trash2Icon } from 'lucide-react'

import { useAgentAccess } from '@/components/agent/agent-access-context'
import { Button } from '@/components/ui/button'

export function EditOnlyAddButton({ label, onClick }: { label: string; onClick: () => void }) {
  const { canEdit } = useAgentAccess()
  if (!canEdit) return null
  return (
    <Button size="sm" variant="ghost" onClick={onClick}>
      <PlusIcon className="size-3.5" />
      {label}
    </Button>
  )
}

interface RowProps {
  icon: ReactNode
  name: string
  callName?: string
  note?: string
  locked?: string
  onRemove: () => void
}

export function Row({ icon, name, callName, note, locked, onRemove }: RowProps) {
  const tc = useTranslations('common')
  const { canEdit } = useAgentAccess()
  return (
    <div className="flex items-center justify-between px-4 py-2">
      <div className="flex min-w-0 items-center gap-2">
        {icon}
        {callName ? (
          <span className="min-w-0">
            <span className="block truncate text-sm">{name}</span>
            <span className="block break-all font-mono text-xs text-muted-foreground">
              {callName}
            </span>
          </span>
        ) : (
          <span className="truncate text-sm">{name}</span>
        )}
        {note ? <span className="shrink-0 text-xs text-muted-foreground">{note}</span> : null}
      </div>
      {canEdit && locked ? (
        <span className="flex size-8 shrink-0 items-center justify-center" title={locked}>
          <LockIcon className="size-3.5 text-muted-foreground" aria-hidden />
          <span className="sr-only">{locked}</span>
        </span>
      ) : canEdit ? (
        <div className="flex shrink-0 items-center gap-1">
          <Button
            variant="ghost"
            size="icon-sm"
            onClick={onRemove}
            aria-label={`${tc('remove')} ${name}`}
          >
            <Trash2Icon className="size-3.5" />
          </Button>
        </div>
      ) : null}
    </div>
  )
}
