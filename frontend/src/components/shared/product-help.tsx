'use client'

import { useState } from 'react'
import Link from 'next/link'
import { CircleHelpIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { useCapability } from '@/lib/hooks/use-resource-permissions'
import { DialogShell } from './dialog-shell'

const guides = [
  ['create', '/agents/new'],
  ['review', '/approvals'],
  ['skills', '/skills'],
] as const

export function ProductHelp({ icon = false }: { icon?: boolean }) {
  const t = useTranslations('common.guide')
  const [open, setOpen] = useState(false)
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-haspopup="dialog"
        className={
          icon
            ? 'moldy-sidebar-control inline-flex size-7 pointer-coarse:size-11 shrink-0 items-center justify-center rounded-lg'
            : 'inline-flex min-h-6 pointer-coarse:min-h-11 pointer-coarse:min-w-11 items-center text-sm font-medium text-primary-strong-text underline underline-offset-4'
        }
        title={t('title')}
        aria-label={icon ? t('title') : t('more')}
      >
        {icon ? <CircleHelpIcon className="size-4" aria-hidden /> : t('more')}
      </button>
      {open && (
        <DialogShell open onOpenChange={setOpen} size="sm" height="auto">
          <DialogShell.Header title={t('title')} description={t('access')} />
          <DialogShell.Body>
            <HelpLinks onNavigate={() => setOpen(false)} />
          </DialogShell.Body>
        </DialogShell>
      )}
    </>
  )
}

function HelpLinks({ onNavigate }: { onNavigate: () => void }) {
  const t = useTranslations('common.guide')
  const canCreate = useCapability('cap_create_agent')
  return (
    <ol className="space-y-5">
      {guides
        .filter(([topic]) => topic !== 'create' || canCreate)
        .map(([topic, href]) => (
          <li key={topic} className="space-y-1">
            <Link
              href={href}
              className="inline-flex min-h-6 items-center font-semibold text-primary-strong-text underline underline-offset-4 pointer-coarse:min-h-11"
              onClick={onNavigate}
            >
              {t(topic)}
            </Link>
            <p className="text-sm leading-relaxed text-muted-foreground">{t(`${topic}Hint`)}</p>
          </li>
        ))}
    </ol>
  )
}
