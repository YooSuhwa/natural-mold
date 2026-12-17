'use client'

import { useAuiState } from '@assistant-ui/react'
import { useEffect, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { apiFetch } from '@/lib/api/client'
import { useApprovalNavigation } from '@/components/chat/approval-navigation'
import { Button } from '@/components/ui/button'
import { ImageConsent, readCost } from './image-consent'

type Choice = { batch_id: string; digest: string; cost: unknown }

export function PreparedImages({ runId }: { runId: string }) {
  const call = useAuiState(({ thread }) => {
    for (let i = thread.messages.length - 1; i >= 0; i--) {
      const message = thread.messages[i]
      if (message.role === 'user') break
      for (const part of [...message.content].reverse()) {
        if (part.type === 'tool-call' && part.toolName === 'prepare_image_batch')
          return part.toolCallId
      }
    }
    return null
  })
  return call ? <Offer key={call} runId={runId} /> : null
}

function Offer({ runId }: { runId: string }) {
  const navigation = useApprovalNavigation()
  const t = useTranslations('chat.approval')
  const url = '/api/approvals/runs/' + encodeURIComponent(runId) + '/prepared-images'
  const [choice, setChoice] = useState<Choice | null>(null)
  const [status, setStatus] = useState<'ready' | 'pending' | 'done' | 'failed'>('ready')
  const busy = useRef(false)
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const load = async (attempt: number) => {
      try {
        const result = await apiFetch<Choice | null>(url, {
          signal: controller.signal,
          cache: 'no-store',
        })
        if (controller.signal.aborted) return
        if (result) {
          const remaining = Date.parse(readCost(result.cost, 0)?.expires_at ?? '') - Date.now()
          if (!(remaining > 0)) return
          setChoice(result)
          timer = setTimeout(() => setChoice(null), remaining)
        } else if (attempt < 8) timer = setTimeout(() => void load(attempt + 1), 1000)
      } catch {
        if (!controller.signal.aborted) setStatus('failed')
      }
    }
    void load(0)
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [url])
  if (status === 'failed') return <p role="alert">{t('priorFailed')}</p>
  if (status === 'done') return <p role="status">{t('priorDone')}</p>
  if (!choice) return null
  const cost = readCost(choice.cost, 0)
  if (!cost || cost.items.length !== 2) return null
  const accept = async () => {
    if (busy.current) return
    busy.current = true
    setStatus('pending')
    try {
      await apiFetch(url, {
        method: 'POST',
        body: JSON.stringify({ batch_id: choice.batch_id, digest: choice.digest }),
      })
      setStatus('done')
    } catch {
      setStatus('failed')
    }
  }
  return (
    <section
      ref={status === 'ready' ? navigation?.registerOffer : undefined}
      tabIndex={-1}
      aria-label={t('priorAllow')}
      className="max-h-64 space-y-2 overflow-y-auto rounded-lg border bg-card p-3"
    >
      <ImageConsent cost={cost} />
      <Button size="sm" disabled={status === 'pending'} onClick={accept}>
        {t('priorAllow')}
      </Button>
    </section>
  )
}
