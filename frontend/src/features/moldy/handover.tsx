'use client'

import { useEffect, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'
import { apiFetch } from '@/lib/api/client'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'

type Props = {
  conversation: string
  main: MainContext
  refresh: () => Promise<unknown>
}

export function ContinueMain({ conversation, main, refresh }: Props) {
  const t = useTranslations('moldyHome')
  const [busy, setBusy] = useState(false)
  const [failed, setFailed] = useState(false)
  const pending = useRef<AbortController | null>(null)
  const request = useRef<string | null>(null)
  useEffect(() => () => pending.current?.abort(), [])
  async function advance() {
    if (pending.current) return
    const scope = currentOrgScope()
    const controller = new AbortController()
    pending.current = controller
    request.current ??= crypto.randomUUID()
    setBusy(true)
    setFailed(false)
    try {
      await apiFetch('/api/moldy/sessions', {
        method: 'POST',
        signal: controller.signal,
        body: JSON.stringify({
          mode: 'main',
          intent: 'continue',
          request_id: request.current,
          expected_generation: main.main_generation,
          previous: { conversation_id: conversation, main },
        }),
      })
    } catch {
      if (!controller.signal.aborted && isOrgScopeCurrent(scope)) setFailed(true)
    } finally {
      if (!controller.signal.aborted && isOrgScopeCurrent(scope)) await refresh()
      pending.current = null
      if (!controller.signal.aborted) setBusy(false)
    }
  }
  return (
    <div className="flex flex-wrap items-center gap-2 rounded-lg border p-3 text-sm">
      <p className="min-w-0 flex-1 basis-56">{t('handoverHelp')}</p>
      <Button type="button" disabled={busy} onClick={() => void advance()}>
        {t('handover')}
      </Button>
      {failed && <p role="alert">{t('handoverError')}</p>}
    </div>
  )
}
