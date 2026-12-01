'use client'

import type { ReactNode } from 'react'
import Link from 'next/link'
import { ChevronLeftIcon, ChevronRightIcon, HomeIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'

export function BuilderPageShell({
  children,
  sessionId,
}: {
  readonly children: ReactNode
  readonly sessionId?: string | null
}) {
  const t = useTranslations('agent.conversational')
  return (
    <div className="flex min-h-0 flex-1 flex-col bg-background">
      <header className="flex shrink-0 items-center gap-3.5 border-b border-[var(--builder-border)] bg-[var(--builder-surface)] px-7 py-3.5">
        <Link href="/" aria-label={t('back')}>
          <Button
            variant="outline"
            size="icon-sm"
            className="size-8 rounded-lg border-[var(--builder-border)] moldy-builder-color-ink-2"
            aria-label={t('back')}
          >
            <ChevronLeftIcon className="size-3.5" strokeWidth={2} />
          </Button>
        </Link>

        <nav className="flex items-center gap-1.5 moldy-ui-body-sm moldy-builder-color-muted">
          <HomeIcon className="size-3.5 opacity-55" />
          <span>{t('breadcrumb.create')}</span>
          <ChevronRightIcon className="size-3 opacity-45" />
          <span className="font-semibold moldy-builder-color-ink">
            {t('breadcrumb.conversational')}
          </span>
        </nav>

        <div className="flex-1" />

        {sessionId && (
          <div className="inline-flex items-center gap-1.5 rounded-md border border-[var(--builder-border)] bg-[var(--builder-surface-alt)] px-2.5 py-1 font-mono moldy-ui-caption moldy-builder-color-muted">
            <span className="moldy-status-success moldy-status-dot-soft size-1.5" />
            {t('sessionLabel', { id: sessionId.slice(0, 8) })}
          </div>
        )}
      </header>

      <div className="flex min-h-0 flex-1 flex-col">{children}</div>
    </div>
  )
}
