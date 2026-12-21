'use client'

import { MainChangesLocked, type MenuPanel } from './home-panels'
import { HomeSheetContent } from './home-sheet'
import { useContext, useCallback, useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import { useTranslations } from 'next-intl'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { Button, buttonVariants } from '@/components/ui/button'
import {
  Sheet,
  SheetHeader,
  SheetTitle,
  SheetDescription,
  SheetTrigger,
} from '@/components/ui/sheet'
import { apiFetch } from '@/lib/api/client'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'

export type DocumentSkill = {
  format: 'docx' | 'xlsx' | 'pptx'
  state: 'linked' | 'pending' | 'inspecting' | 'review' | 'sandbox' | 'unavailable' | 'restricted'
}

export function DocumentSkills({
  panel,
  items,
  generation,
  refresh,
}: {
  panel?: MenuPanel
  items: DocumentSkill[]
  generation: number
  refresh: () => Promise<unknown>
}) {
  const t = useTranslations('moldyHome.documents')
  const locked = useContext(MainChangesLocked)
  const nav = useTranslations('moldyHome.nav')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>()
  const request = useRef<string | null>(null)
  const [open, setOpen] = useState(false)
  const [reading, setReading] = useState(false)
  const [readError, setReadError] = useState<unknown>()
  const remaining = useRef(0)
  const opening = useRef(0)
  const inspecting = items.some((item) => item.state === 'inspecting')
  const read = useCallback(async () => {
    const scope = currentOrgScope()
    const token = ++opening.current
    setReading(true)
    setReadError(undefined)
    try {
      await refresh()
    } catch (cause) {
      if (isOrgScopeCurrent(scope) && token === opening.current) setReadError(cause)
    } finally {
      if (isOrgScopeCurrent(scope) && token === opening.current) setReading(false)
    }
  }, [refresh])
  useEffect(() => {
    if (!open || reading || busy || readError != null || !inspecting || remaining.current <= 0)
      return
    const scope = currentOrgScope()
    const timer = window.setTimeout(() => {
      if (isOrgScopeCurrent(scope)) {
        remaining.current -= 1
        void read()
      }
    }, 5000)
    return () => window.clearTimeout(timer)
  }, [open, reading, busy, readError, inspecting, read])
  function toggle(next: boolean) {
    setOpen(next)
    if (next) {
      remaining.current = 24
      void read()
    } else {
      opening.current += 1
      remaining.current = 0
    }
  }
  async function prepare() {
    if (locked || busy || reading || readError != null) return
    const scope = currentOrgScope()
    setBusy(true)
    setError(undefined)
    request.current ??= crypto.randomUUID()
    try {
      await apiFetch('/api/moldy/sessions', {
        method: 'POST',
        body: JSON.stringify({
          request_id: request.current,
          mode: 'main',
          intent: 'prepare_documents',
          expected_generation: generation,
        }),
      })
      if (!isOrgScopeCurrent(scope)) return
      request.current = null
      await read()
    } catch (cause) {
      if (isOrgScopeCurrent(scope)) setError(cause)
    } finally {
      setBusy(false)
    }
  }
  return (
    <Sheet handle={panel?.handle} open={open} onOpenChange={toggle}>
      {!panel && <SheetTrigger render={<Button variant="outline" />}>{t('title')}</SheetTrigger>}
      <HomeSheetContent finalFocus={panel?.focus} className="overflow-y-auto">
        <SheetHeader>
          <SheetTitle>{t('title')}</SheetTitle>
          <SheetDescription>{t('description')}</SheetDescription>
        </SheetHeader>
        <div className="flex flex-col gap-4 px-4">
          {readError != null ? (
            <ApiErrorState error={readError} onRetry={() => void read()} />
          ) : (
            <>
              <dl aria-busy={reading} aria-live="polite" className="flex flex-col gap-3">
                {items.map((item) => (
                  <div key={item.format} className="flex items-start justify-between gap-4">
                    <dt className="font-medium">{item.format.toUpperCase()}</dt>
                    <dd className="text-right text-muted-foreground">{t(item.state)}</dd>
                  </div>
                ))}
              </dl>
              <Link
                data-slot="button"
                href="/skills"
                className={buttonVariants({ variant: 'outline' })}
              >
                {t('inspections')}
              </Link>
              {locked ? (
                <p role="status">{nav('locked')}</p>
              ) : error != null ? (
                <ApiErrorState error={error} onRetry={() => void prepare()} />
              ) : (
                <Button
                  disabled={busy || reading || items.every((item) => item.state === 'restricted')}
                  onClick={() => void prepare()}
                >
                  {busy ? t('checking') : t('check')}
                </Button>
              )}
            </>
          )}
        </div>
      </HomeSheetContent>
    </Sheet>
  )
}
