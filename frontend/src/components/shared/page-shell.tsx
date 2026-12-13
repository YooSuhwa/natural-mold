'use client'

import type { ReactNode } from 'react'

import { DesignScope } from '@/components/ui/design-scope'
import { PageHeader } from '@/components/shared/page-header'
import { ErrorState } from '@/components/shared/error-state'

interface Props {
  pilot?: string
  title: string
  description?: string
  action?: ReactNode
  isError?: boolean
  errorTitle?: string
  errorDescription?: string
  onRetry?: () => void
  children: ReactNode
}

export function PageShell({
  pilot,
  title,
  description,
  action,
  isError,
  errorTitle,
  errorDescription,
  onRetry,
  children,
}: Props) {
  return (
    <DesignScope value={pilot}>
      <div
        data-moldy-pilot={pilot}
        className="moldy-app-surface flex flex-1 flex-col overflow-auto"
      >
        <div className="mx-auto flex w-full max-w-7xl flex-1 flex-col gap-6 px-6 py-7 pb-20 md:px-8">
          <PageHeader title={title} description={description} action={action} />
          {isError ? (
            <ErrorState title={errorTitle} description={errorDescription} onRetry={onRetry} />
          ) : (
            children
          )}
        </div>
      </div>
    </DesignScope>
  )
}
