'use client'

import { useEffect, useEffectEvent, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { API_BASE, ApiError } from '@/lib/api/client'
import { connectionsApi } from '@/lib/api/connections'
import {
  navigateOpenedWindow,
  openNamedPopupWindow,
  watchWindowClosed,
} from '@/lib/browser/window-open'
import type { Connection, ConnectionStart, ConnectionStep } from '@/lib/types/connections'
import { isStaleConnection, refreshConnections } from './use-connections'

type SetupIssue =
  | 'failed'
  | 'cancelled'
  | 'popupBlocked'
  | 'invalidAddress'
  | 'unavailable'
  | 'duplicate'
  | 'inactive'
  | 'stale'

interface SetupOptions {
  version: string
  onConnected: (profile: Connection) => void
  canContinue?: () => boolean
}

function loginUrl(address: string) {
  if (!URL.canParse(address)) return null
  const url = new URL(address)
  if (url.username || url.password) return null
  if (url.protocol === 'https:') return url.href
  if (url.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(url.hostname))
    return url.href
  return null
}

export function useConnectionSetup({ onConnected, canContinue, version }: SetupOptions) {
  const client = useQueryClient()
  const [initialVersion] = useState(version)
  const [step, setStep] = useState<ConnectionStep | null>(null)
  const [issue, setIssue] = useState<SetupIssue | null>(null)
  const [pending, setPending] = useState(false)
  const [opening, setOpening] = useState(false)
  const popup = useRef<Window | null>(null)
  const active = useRef(false)
  const busy = useRef(false)
  const stopWatching = useRef<(() => void) | null>(null)

  function release() {
    stopWatching.current?.()
    stopWatching.current = null
    popup.current?.close()
    popup.current = null
  }

  useEffect(() => {
    active.current = true
    return () => {
      active.current = false
      release()
    }
  }, [])

  function current() {
    return active.current && canContinue?.() !== false
  }

  async function advance(request: () => Promise<ConnectionStep>, expectedId = step?.connection_id) {
    if (busy.current || !current()) return
    busy.current = true
    setPending(true)
    setIssue(null)
    try {
      const next = await request()
      if (!current()) return
      if (expectedId && expectedId !== next.connection_id) {
        setIssue('failed')
        return
      }
      setStep(next)
      if (next.kind !== 'active') return
      const profile = await connectionsApi.get(next.connection_id)
      if (!current()) return
      if (profile.id !== next.connection_id || profile.status !== 'active') {
        setIssue('inactive')
        return
      }
      await refreshConnections(client)
      if (current()) onConnected(profile)
    } catch (error) {
      if (!current()) return
      if (isStaleConnection(error)) {
        setIssue('stale')
        void refreshConnections(client)
      } else if (error instanceof ApiError && error.status === 403) setIssue('unavailable')
      else if (error instanceof ApiError && error.code === 'connection_label_taken')
        setIssue('duplicate')
      else setIssue('failed')
    } finally {
      busy.current = false
      if (active.current) setPending(false)
    }
  }

  function check(id: string) {
    if (!step || step.connection_id !== id || issue === 'cancelled') return
    return advance(async () => ({ kind: 'active', connection_id: id, version: step.version }))
  }

  const onMessage = useEffectEvent((event: MessageEvent<unknown>) => {
    if (step?.kind !== 'redirect' || !popup.current || event.source !== popup.current) return
    const origin = URL.canParse(API_BASE) ? new URL(API_BASE).origin : window.location.origin
    if (event.origin !== origin && event.origin !== window.location.origin) return
    const data = event.data
    if (!data || typeof data !== 'object' || !('type' in data) || !('connectionId' in data)) return
    if (data.connectionId !== step.connection_id) return
    if (data.type !== 'moldy.oauth.completed' && data.type !== 'moldy.oauth.failed') return
    release()
    setOpening(false)
    if (data.type === 'moldy.oauth.failed') {
      setIssue('cancelled')
      void refreshConnections(client)
      return
    }
    void check(step.connection_id)
  })

  useEffect(() => {
    function listen(event: MessageEvent<unknown>) {
      onMessage(event)
    }
    window.addEventListener('message', listen)
    return () => window.removeEventListener('message', listen)
  }, [])

  function authorize() {
    if (step?.kind !== 'redirect' || !current() || popup.current || issue === 'cancelled') return
    const url = loginUrl(step.authorization_url)
    if (!url) {
      setIssue('invalidAddress')
      return
    }
    const win = openNamedPopupWindow(
      `moldy-connection-${step.connection_id}`,
      'popup,width=560,height=760',
    )
    if (!win || !navigateOpenedWindow(win, url)) {
      win?.close()
      setIssue('popupBlocked')
      return
    }
    popup.current = win
    setOpening(true)
    setIssue(null)
    stopWatching.current = watchWindowClosed(win, () => {
      release()
      setOpening(false)
      setIssue('cancelled')
      void refreshConnections(client)
    })
  }

  return {
    issue,
    pending: pending || opening,
    step,
    authorize,
    start: (input: ConnectionStart) => advance(() => connectionsApi.start(input, initialVersion)),
    reconnect: (id: string, scopes?: string[]) =>
      advance(() => connectionsApi.reconnect(id, scopes, initialVersion), id),
    complete: (id: string, data: Record<string, unknown>) =>
      step?.kind === 'form' && id === step.connection_id
        ? advance(() => connectionsApi.complete(id, data, step.version))
        : undefined,
    check,
  }
}
