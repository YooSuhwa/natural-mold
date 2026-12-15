'use client'

import { useEffect, useState } from 'react'
import { useTranslations } from 'next-intl'
import { cn } from '@/lib/utils'

const stepLabels = {
  read_studio_reference: 'lastReference',
  compose_studio_draft: 'lastDraft',
  inspect_saved_document: 'lastDocument',
  revise_saved_document: 'lastRevision',
  export_saved_pdf: 'lastPdf',
  execute_in_skill: 'lastSkill',
  web_scraper: 'lastSource',
} as const

interface WittyLoadingMessageProps {
  className?: string
  runKey: string
  responding?: boolean
  startedAt?: number
  lastTool?: string
  afterToolError?: boolean
}

export function WittyLoadingMessage({
  className,
  runKey,
  responding,
  startedAt,
  lastTool,
  afterToolError,
}: WittyLoadingMessageProps) {
  const t = useTranslations('chat.loading')
  const state = responding ? 'responding' : 'waiting'
  const pool = Object.values(t.raw(`witty.${state}`) as Record<string, string>)
  const seed = Array.from(runKey).reduce((hash, c) => (hash * 31 + c.charCodeAt(0)) >>> 0, 0)
  const [mounted] = useState(() => Date.now())
  const [now, setNow] = useState(mounted)
  const last =
    lastTool && Object.hasOwn(stepLabels, lastTool)
      ? t(stepLabels[lastTool as keyof typeof stepLabels])
      : null
  const status = afterToolError || (responding && last) ? t(state) : last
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
      <span className={cn(!status && 'sr-only')} role="status">
        {status ?? t(state)}
      </span>
      {seconds >= 30 ? (
        <span className="tabular-nums">
          {status ? '· ' : null}
          {elapsed}
        </span>
      ) : status ? null : (
        <span aria-hidden>{pool[seed % pool.length] ?? t(state)}</span>
      )}
    </div>
  )
}
