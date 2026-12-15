'use client'

import { useEffect, useState } from 'react'
import { useTranslations } from 'next-intl'
import { cn } from '@/lib/utils'

interface WittyLoadingMessageProps {
  className?: string
  runKey: string
  responding?: boolean
  startedAt?: number
  lastTool?: string
}

export function WittyLoadingMessage({
  className,
  runKey,
  responding,
  startedAt,
  lastTool,
}: WittyLoadingMessageProps) {
  const t = useTranslations('chat.loading')
  const state = responding ? 'responding' : 'waiting'
  const pool = Object.values(t.raw(`witty.${state}`) as Record<string, string>)
  const seed = Array.from(runKey).reduce((hash, c) => (hash * 31 + c.charCodeAt(0)) >>> 0, 0)
  const [mounted] = useState(() => Date.now())
  const [now, setNow] = useState(mounted)
  const last =
    lastTool === 'read_studio_reference'
      ? t('lastReference')
      : lastTool === 'compose_studio_draft'
        ? t('lastDraft')
        : lastTool === 'inspect_saved_document'
          ? t('lastDocument')
          : lastTool === 'web_scraper'
            ? t('lastSource')
            : null
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [])
  const seconds = Math.max(0, Math.floor((now - (startedAt ?? mounted)) / 1000))
  const elapsed =
    seconds < 60
      ? t('elapsed', { count: seconds })
      : t('elapsedMinutes', { minutes: Math.floor(seconds / 60), seconds: seconds % 60 })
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
        <span className="tabular-nums">
          {last && !responding ? <>{last} · </> : null}
          {elapsed}
        </span>
      ) : (
        <span aria-hidden>{pool[seed % pool.length] ?? t(state)}</span>
      )}
    </div>
  )
}
