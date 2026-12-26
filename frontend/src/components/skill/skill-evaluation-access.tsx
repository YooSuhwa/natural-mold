'use client'

import { createContext, useContext, useEffect, useState, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { ApiError } from '@/lib/api/client'

const AccessRevoked = createContext<(() => void) | null>(null)

export function EvaluationAccess({
  children,
  onRetry,
  onRevoke,
}: {
  readonly children: ReactNode
  readonly onRetry?: () => Promise<boolean>
  readonly onRevoke: () => void
}) {
  const t = useTranslations('skill.detailDialog.evaluation.agent')
  const [denied, setDenied] = useState(false)
  const [retrying, setRetrying] = useState(false)
  async function retry() {
    setRetrying(true)
    try {
      const allowed = await onRetry?.()
      setDenied(allowed === false)
    } catch {
      setDenied(true)
    } finally {
      setRetrying(false)
    }
  }
  if (denied)
    return (
      <div role="alert">
        {t('accessLost')}
        <Button
          className="min-h-11"
          variant="link"
          onClick={() => void retry()}
          disabled={retrying}
        >
          {t(retrying ? 'reviewAccess' : 'reload')}
        </Button>
      </div>
    )
  return (
    <AccessRevoked.Provider
      value={() => {
        setDenied(true)
        onRevoke()
      }}
    >
      {children}
    </AccessRevoked.Provider>
  )
}

export function useEvaluationAccessCheck(error: unknown) {
  const revoke = useContext(AccessRevoked)
  useEffect(() => {
    if (error instanceof ApiError && (error.status === 401 || error.status === 403)) revoke?.()
  }, [error, revoke])
}
