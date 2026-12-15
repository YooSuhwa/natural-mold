'use client'

import { useState } from 'react'
import Link from 'next/link'
import { useTranslations } from 'next-intl'

import { useAgentReadiness } from '@/lib/hooks/use-readiness'

import { readinessItemAction } from './readiness-actions'
import { ReadinessDialog } from './readiness-dialog'

interface AuthCardConnectProps {
  readonly agentId: string
  readonly resourceNames: readonly string[]
  readonly disabled: boolean
  readonly canContinue?: () => boolean
  readonly onConnected: () => void
}

export function AuthCardConnect({
  agentId,
  resourceNames,
  disabled,
  canContinue,
  onConnected,
}: AuthCardConnectProps) {
  const t = useTranslations('readiness.authCard')
  const { data } = useAgentReadiness(agentId)
  const [open, setOpen] = useState(false)
  if (!data) return null
  const bindable = data.items.some(
    (item) =>
      readinessItemAction(item, agentId)?.type === 'bind' &&
      resourceNames.includes(item.name ?? ''),
  )
  if (!bindable) {
    return (
      <p className="w-full text-xs text-muted-foreground">
        {t('reconnectNote')}{' '}
        <Link href="/settings/credentials" className="text-primary-strong-text hover:underline">
          {t('openCredentials')}
        </Link>
      </p>
    )
  }
  return (
    <>
      <button
        type="button"
        disabled={disabled}
        onClick={() => {
          if (canContinue?.() !== false) setOpen(true)
        }}
        className="rounded-full bg-muted px-4 py-2 text-xs font-medium text-foreground transition-[background-color,opacity] hover:bg-muted/80 disabled:cursor-not-allowed disabled:opacity-60"
      >
        {t('connect')}
      </button>
      {open ? (
        <ReadinessDialog
          open
          onOpenChange={setOpen}
          agentId={agentId}
          canContinue={canContinue}
          onConnected={() => {
            if (canContinue?.() === false) return
            setOpen(false)
            onConnected()
          }}
        />
      ) : null}
    </>
  )
}
