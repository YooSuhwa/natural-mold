'use client'

import { useState, useEffect, useRef, useMemo } from 'react'
import { useTranslations } from 'next-intl'
import { cn } from '@/lib/utils'

const WITTY_MESSAGE_COUNT = 27
const ROTATE_INTERVAL_MS = 3000
const FADE_DURATION_MS = 300

interface WittyLoadingMessageProps {
  className?: string
}

let _currentMessage: string | null = null
let _recent: string[] = []
let _nextRotateAt = 0

export function WittyLoadingMessage({ className }: WittyLoadingMessageProps) {
  const t = useTranslations('chat.loading.witty')
  const messages = useMemo(
    () => Array.from({ length: WITTY_MESSAGE_COUNT }, (_, i) => t(String(i))),
    [t],
  )

  const [message, setMessage] = useState(() => {
    if (_currentMessage !== null && messages.includes(_currentMessage)) {
      return _currentMessage
    }
    const initial = pickRandom(messages, _recent)
    _currentMessage = initial
    _recent = [..._recent.slice(-4), initial]
    _nextRotateAt = Date.now() + ROTATE_INTERVAL_MS
    return initial
  })
  const [fading, setFading] = useState(false)

  const messagesRef = useRef(messages)
  useEffect(() => {
    messagesRef.current = messages
  }, [messages])

  useEffect(() => {
    let cancelled = false

    const scheduleNext = () => {
      const wait = Math.max(0, _nextRotateAt - Date.now())
      const timer = setTimeout(() => {
        if (cancelled) return
        setFading(true)
        setTimeout(() => {
          if (cancelled) return
          const next = pickRandom(messagesRef.current, _recent)
          _recent = [..._recent.slice(-4), next]
          _currentMessage = next
          _nextRotateAt = Date.now() + ROTATE_INTERVAL_MS
          setMessage(next)
          setFading(false)
          scheduleNext()
        }, FADE_DURATION_MS)
      }, wait)
      return timer
    }

    const timer = scheduleNext()
    return () => {
      cancelled = true
      clearTimeout(timer)
    }
  }, [])

  return (
    <div className={cn('flex items-center gap-3', className)} data-moldy-witty-loading="true">
      <ThinkingDots />
      <span
        className={cn(
          'text-xs text-muted-foreground transition-opacity duration-300',
          fading ? 'opacity-0' : 'opacity-100',
        )}
      >
        {message}
      </span>
    </div>
  )
}

function ThinkingDots() {
  return (
    <div className="flex items-center gap-1.5">
      <span className="size-2 animate-pulse rounded-full bg-primary/50 [animation-delay:0ms] [animation-duration:1.4s]" />
      <span className="size-2 animate-pulse rounded-full bg-primary/50 [animation-delay:200ms] [animation-duration:1.4s]" />
      <span className="size-2 animate-pulse rounded-full bg-primary/50 [animation-delay:400ms] [animation-duration:1.4s]" />
    </div>
  )
}

function pickRandom(pool: string[], recent: string[]): string {
  const available = pool.filter((m) => !recent.includes(m))
  const source = available.length > 0 ? available : pool
  return source[Math.floor(Math.random() * source.length)]
}
