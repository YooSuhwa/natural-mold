'use client'

import type { MenuPanel } from './home-panels'
import { useEffect, useRef, useState, useCallback } from 'react'
import { useTranslations } from 'next-intl'
import { ApiError, apiFetch } from '@/lib/api/client'
import { conversationGateFailureFromError } from '@/lib/chat-runs/conversation-gate-error'
import {
  currentOrgScope,
  isOrgScopeCurrent,
  signalForOrgScope,
} from '@/lib/org-scope/org-scope-signal'
import { Button } from '@/components/ui/button'
import { DialogShell } from '@/components/shared/dialog-shell'
import { Textarea } from '@/components/ui/textarea'
import styles from './home.module.css'

const sessions = '/api/moldy/private/sessions'
const storedTab = 'moldy.private.resume.v1'
type Snapshot = {
  session_id: string
  expires_at: string
  revision: number
  pending: boolean
  messages: { role: 'user' | 'assistant'; text: string }[]
}
type Lease = Pick<Snapshot, 'session_id'> & { lease: string }
type Open = Snapshot & Lease
function headers(token: string) {
  return { 'X-Moldy-Private-Tab': token }
}
function clearStored() {
  try {
    sessionStorage.removeItem(storedTab)
  } catch {}
}
function readStored() {
  try {
    const raw = sessionStorage.getItem(storedTab)
    clearStored()
    if (raw === 'open') return 'duplicate'
    const [id, ref] = raw?.split('.') ?? []
    return id && ref && /^[a-f0-9-]{36}$/.test(id) && /^[a-f0-9-]{36}$/.test(ref)
      ? { id, ref }
      : undefined
  } catch {
    return undefined
  }
}
async function end(active: Lease) {
  return apiFetch(sessions + '/' + active.session_id, {
    method: 'DELETE',
    headers: headers(active.lease),
    keepalive: true,
  })
}
export function PrivateDialog({
  panel,
  model,
  disabled,
}: {
  panel?: MenuPanel
  model: { id: string; display_name: string } | undefined
  disabled: boolean
}) {
  const t = useTranslations('moldyHome.temporary')
  const gate = useTranslations('chat.page.recovery')
  const [open, setOpen] = useState(false)
  const [snapshot, setSnapshot] = useState<Snapshot>()
  const [text, setText] = useState('')
  const [error, setError] = useState<string>()
  const [busy, setBusy] = useState(false)
  const [concealed, setConcealed] = useState(false)
  const [ended, setEnded] = useState(false)
  const current = useRef<Lease | null>(null)
  const generation = useRef(0)
  const [pending, setPending] = useState(false)
  const invalidate = useCallback(() => {
    generation.current++
  }, [])
  const [scope] = useState(currentOrgScope)

  function reset() {
    generation.current++
    current.current = null
    setPending(false)
    setConcealed(false)
    clearStored()
    setSnapshot(undefined)
    setText('')
    setBusy(false)
    setError(undefined)
  }

  function accept(tab: Open) {
    try {
      sessionStorage.setItem(storedTab, 'open')
    } catch {}
    current.current = { session_id: tab.session_id, lease: tab.lease }
    setConcealed(false)
    setSnapshot(tab)
    setBusy(false)
  }

  useEffect(() => {
    let hiding = false
    const onAbort = () => {
      reset()
      setOpen(false)
    }
    const signal = signalForOrgScope(scope, sessions)
    signal?.addEventListener('abort', onAbort)
    const restore = () => {
      hiding = false
      const stored = readStored()
      if (!stored || !isOrgScopeCurrent(scope)) return
      if (stored === 'duplicate') {
        setOpen(true)
        return
      }
      const epoch = ++generation.current
      setOpen(true)
      setBusy(true)
      void apiFetch<Open>(sessions + '/' + stored.id + '/resume', {
        method: 'POST',
        headers: headers(stored.ref),
      })
        .then((tab) => {
          if (epoch === generation.current && isOrgScopeCurrent(scope)) accept(tab)
          else if (isOrgScopeCurrent(scope)) void end(tab).catch(() => undefined)
        })
        .catch(() => {
          if (epoch === generation.current) {
            setBusy(false)
            setError(t('lost'))
          }
        })
    }
    const hide = () => {
      hiding = true
      const tab = current.current
      reset()
      if (!tab || !isOrgScopeCurrent(scope)) return
      const ref = crypto.randomUUID()
      try {
        sessionStorage.setItem(storedTab, tab.session_id + '.' + ref)
      } catch {
        void end(tab).catch(() => undefined)
        return
      }
      void apiFetch(sessions + '/' + tab.session_id + '/release', {
        method: 'POST',
        headers: headers(tab.lease),
        body: JSON.stringify({ resume: ref }),
        keepalive: true,
      }).catch(() => undefined)
    }
    const show = (event: PageTransitionEvent) => {
      if (event.persisted) restore()
    }
    const timer = setTimeout(restore, 0)
    window.addEventListener('pagehide', hide)
    window.addEventListener('pageshow', show)
    return () => {
      clearTimeout(timer)
      signal?.removeEventListener('abort', onAbort)
      window.removeEventListener('pagehide', hide)
      window.removeEventListener('pageshow', show)
      if (hiding) return
      invalidate()
      const tab = current.current
      current.current = null
      if (tab && isOrgScopeCurrent(scope)) void end(tab).catch(() => undefined)
    }
  }, [scope, t, invalidate])

  useEffect(() => {
    if (!snapshot) return
    const timeout = setTimeout(
      () => {
        reset()
        setEnded(true)
        setError(t('expired'))
      },
      Math.max(0, Date.parse(snapshot.expires_at) - Date.now()),
    )
    return () => clearTimeout(timeout)
  }, [snapshot, t])

  useEffect(() => {
    const change = () => {
      if (document.hidden && current.current) setConcealed(true)
    }
    document.addEventListener('visibilitychange', change)
    return () => document.removeEventListener('visibilitychange', change)
  }, [])

  useEffect(() => {
    const tab = current.current
    if (!concealed || busy || !tab || !snapshot || ended) return
    const epoch = generation.current
    const controller = new AbortController()
    const confirm = () => {
      if (document.hidden || controller.signal.aborted || !isOrgScopeCurrent(scope)) return
      void apiFetch<Snapshot>(sessions + '/' + tab.session_id + '/snapshot', {
        headers: headers(tab.lease),
        cache: 'no-store',
        signal: controller.signal,
      })
        .then((next) => {
          if (
            controller.signal.aborted ||
            generation.current !== epoch ||
            document.hidden ||
            !isOrgScopeCurrent(scope)
          )
            return
          if (next.revision !== snapshot.revision) setText('')
          setSnapshot(next)
          setPending(next.pending)
          setConcealed(false)
        })
        .catch(() => {
          if (controller.signal.aborted || generation.current !== epoch) return
          reset()
          setEnded(true)
          setError(t('lost'))
        })
    }
    document.addEventListener('visibilitychange', confirm)
    confirm()
    return () => {
      controller.abort()
      document.removeEventListener('visibilitychange', confirm)
    }
  }, [concealed, snapshot, busy, ended, scope, t])

  async function close() {
    const tab = current.current
    reset()
    if (tab && isOrgScopeCurrent(scope)) {
      setEnded(true)
      try {
        await end(tab)
      } catch (cause) {
        if (!(cause instanceof ApiError && cause.status === 404)) {
          current.current = tab
          setError(t('endFailed'))
          return
        }
      }
    }
    setOpen(false)
    setEnded(false)
  }

  async function submit() {
    if (busy || concealed || ended || !model || !isOrgScopeCurrent(scope)) return
    const tab = current.current
    const epoch = generation.current
    setBusy(true)
    setError(undefined)
    try {
      if (!tab) {
        const next = await apiFetch<Open>(sessions, {
          method: 'POST',
          body: JSON.stringify({ model_id: model.id }),
        })
        if (epoch === generation.current && isOrgScopeCurrent(scope)) accept(next)
        else if (isOrgScopeCurrent(scope)) void end(next).catch(() => undefined)
        return
      }
      if (!snapshot) return
      const path = sessions + '/' + tab.session_id
      const fetchOptions = { headers: headers(tab.lease), cache: 'no-store' as const }
      const checking = snapshot.pending || pending
      const id = crypto.randomUUID()
      if (!checking) setPending(true)
      const next = checking
        ? await apiFetch<Snapshot>(path + '/snapshot', fetchOptions)
        : await apiFetch<Snapshot>(path + '/runs', {
            ...fetchOptions,
            method: 'POST',
            body: JSON.stringify({ request_id: id, revision: snapshot.revision, text }),
          })
      if (epoch !== generation.current || !isOrgScopeCurrent(scope)) return
      setSnapshot(next)
      if (!next.pending) {
        setPending(false)
        if (next.messages.length > snapshot.messages.length) setText('')
        else setError(t('failed'))
      }
    } catch (cause) {
      if (epoch !== generation.current || !isOrgScopeCurrent(scope)) return
      const denial = conversationGateFailureFromError(cause)
      if (
        cause instanceof ApiError &&
        (cause.status === 404 ||
          cause.status === 403 ||
          cause.status === 401 ||
          (cause.status === 409 && cause.code === 'MOLDY_PRIVATE_UNAVAILABLE'))
      ) {
        reset()
        setEnded(true)
        setError(t('lost'))
      } else {
        if (denial || (cause instanceof ApiError && cause.status === 422)) setPending(false)
        setError(denial ? gate(denial.notice) : t('failed'))
      }
    } finally {
      if (epoch === generation.current) setBusy(false)
    }
  }

  const checking = !!snapshot && (snapshot.pending || pending)
  return (
    <>
      {!panel && (
        <Button variant="ghost" disabled={disabled || !model} onClick={() => setOpen(true)}>
          {t('title')}
        </Button>
      )}
      <DialogShell
        handle={panel?.handle}
        finalFocus={panel?.focus}
        className={styles.actionPanel}
        height="auto"
        size="lg"
        open={open}
        onOpenChange={(next) => {
          if (!next) void close()
          else if (!disabled && model) setOpen(true)
        }}
      >
        <DialogShell.Header className="pe-16" title={t('title')} description={t('retention')} />
        <DialogShell.Body>
          <div data-moldy-pilot="home" className="flex min-w-0 flex-col gap-4">
            <p className="text-sm text-muted-foreground">
              {t('provider', { model: model?.display_name ?? '' })}
            </p>
            {concealed && <p role="status">{t('busy')}</p>}
            {!concealed && !ended && snapshot && (
              <>
                <div
                  role="log"
                  aria-label={t('title')}
                  className="min-h-24 space-y-2 overflow-y-auto"
                >
                  {snapshot.messages.map((message, index) => (
                    <p key={index} className="whitespace-pre-wrap break-words">
                      <strong>{t(message.role)} </strong>
                      {message.text}
                    </p>
                  ))}
                </div>
                <Textarea
                  autoComplete="off"
                  spellCheck={false}
                  maxLength={8000}
                  disabled={busy || checking}
                  value={text}
                  aria-label={t('message')}
                  placeholder={t('message')}
                  onChange={(event) => setText(event.target.value)}
                  onKeyDown={(event) => {
                    if (
                      event.key === 'Enter' &&
                      !event.shiftKey &&
                      !event.nativeEvent.isComposing &&
                      event.keyCode !== 229
                    ) {
                      event.preventDefault()
                      if (text.trim()) void submit()
                    }
                  }}
                />
              </>
            )}
            {error && <p role="alert">{error}</p>}
          </div>
        </DialogShell.Body>
        <DialogShell.Footer>
          <div data-moldy-pilot="home" className="flex flex-wrap justify-end gap-2">
            <Button variant="outline" onClick={() => void close()}>
              {t(snapshot || ended ? 'end' : 'back')}
            </Button>
            {!concealed && !ended && (
              <Button
                disabled={busy || (!!snapshot && !checking && !text.trim())}
                onClick={() => void submit()}
              >
                {t(busy ? 'busy' : !snapshot ? 'start' : checking ? 'check' : 'send')}
              </Button>
            )}
          </div>
        </DialogShell.Footer>
      </DialogShell>
    </>
  )
}
