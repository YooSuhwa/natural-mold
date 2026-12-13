'use client'

import { useEffect, useState } from 'react'
import { useTranslations } from 'next-intl'
import { cn } from '@/lib/utils'

interface WittyLoadingMessageProps {
  className?: string
  runKey: string
  responding?: boolean
  startedAt?: number
}

export function WittyLoadingMessage({
  className,
  runKey,
  responding,
  startedAt,
}: WittyLoadingMessageProps) {
  const t = useTranslations('chat.loading')
  const state = responding ? 'responding' : 'waiting'
  const pool = Object.values(t.raw(`witty.${state}`) as Record<string, string>)
  const seed = Array.from(runKey).reduce((hash, c) => (hash * 31 + c.charCodeAt(0)) >>> 0, 0)
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (startedAt === undefined) return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [startedAt])
  const seconds = startedAt === undefined ? 0 : Math.floor((now - startedAt) / 1000)
  return (
    <div
      data-moldy-witty-loading="true"
      className={cn('flex items-center gap-2 text-xs text-muted-foreground', className)}
    >
      <span aria-hidden className="size-2 rounded-full bg-primary motion-safe:animate-pulse" />
      <span className="sr-only" role="status">
        {t(state)}
      </span>
      {seconds >= 30 ? (
        <span>{t('elapsed', { count: seconds })}</span>
      ) : (
        <span aria-hidden>{pool[seed % pool.length] ?? t(state)}</span>
      )}
    </div>
  )
}
