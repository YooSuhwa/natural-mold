'use client'

import type { ReactNode } from 'react'
import { useTranslations } from 'next-intl'

export function BuilderPageShell({ children }: { readonly children: ReactNode }) {
  const t = useTranslations('agent.new')
  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col bg-background">
      <h1 className="sr-only">{t('pageTitle')}</h1>
      {children}
    </div>
  )
}
