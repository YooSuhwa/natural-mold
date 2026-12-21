'use client'

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { z } from 'zod'
import { apiFetch, ApiError } from '@/lib/api/client'
import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'

export const actions = ['moldy_save_private_draft'] as const
const modes = z.enum(['read_only', 'standard', 'full'])
const revision = z.string().regex(/^[0-9a-f]{64}$/)
const option = z.object({ enabled: z.boolean(), reason: z.string().nullish() })
const state = z
  .object({
    preferred: z.enum(['read_only', 'standard']),
    effective: modes,
    model_busy: z.boolean().default(false),
    revision,
    options: z.object({ read_only: option, standard: option, full: option }),
    expires_at: z.string().datetime({ offset: true }).nullish(),
    reason: z.string().nullish(),
    eligible_actions: z.array(z.string()).default([]),
  })
  .refine((s) =>
    s.effective === 'full'
      ? s.preferred === 'standard' &&
        !!s.expires_at &&
        s.options.full.enabled &&
        s.eligible_actions.includes(actions[0])
      : s.effective === s.preferred,
  )
const previewSchema = z.object({
  preview_id: z.string().uuid(),
  revision,
  action_ids: z.tuple([z.literal(actions[0])]),
  preview_expires_at: z.string().datetime({ offset: true }),
  expires_at: z.string().datetime({ offset: true }),
})
export type Preview = z.infer<typeof previewSchema>
export type Mode = z.infer<typeof modes>
export type Preference = Exclude<Mode, 'full'>
type Notice = 'expired' | 'changed' | 'restricted' | 'read' | 'error' | 'saved' | 'invalid'
export function accessNotice(code?: string): Notice {
  if (code === 'ACCESS_READ_ONLY') return 'read'
  if (code === 'ACCESS_EXPIRED') return 'expired'
  if (code === 'ACCESS_RESTRICTED') return 'restricted'
  if (code === 'ACCESS_INVALID') return 'invalid'
  if (code === 'ACCESS_CHANGED' || code === 'MOLDY_CONTEXT_CHANGED' || code === 'MOLDY_MODEL_BUSY')
    return 'changed'
  return 'error'
}
type Request = {
  supported?: boolean
  value?: unknown
  generation?: number
  main?: MainContext
  conversation?: string | null
  failed: boolean
  fetching: boolean
  refresh: () => Promise<unknown>
}
function usePermissionExpiry(deadline: string | null | undefined, refresh: Request['refresh']) {
  const [notice, setNotice] = useState<{ deadline: string; expired: boolean }>()
  useEffect(() => {
    if (!deadline) return
    const end = Date.parse(deadline)
    const warn = window.setTimeout(
      () => setNotice({ deadline, expired: false }),
      Math.max(0, end - Date.now() - 300_000),
    )
    const expire = window.setTimeout(
      () => {
        setNotice({ deadline, expired: true })
        void refresh()
      },
      Math.max(0, end - Date.now()),
    )
    return () => {
      window.clearTimeout(warn)
      window.clearTimeout(expire)
    }
  }, [deadline, refresh])
  return notice && deadline === notice.deadline ? notice : undefined
}

export function useMainAccess({
  supported,
  value,
  generation,
  main,
  conversation,
  failed,
  fetching,
  refresh,
}: Request) {
  const view = useMemo(() => state.safeParse(value).data, [value])
  const [initial, setInitial] = useState<{ generation?: number; mode: Preference }>()
  const [pending, setPending] = useState(false)
  const [modelSaving, setModelSaving] = useState(false)
  const [notice, setNotice] = useState<Notice>()
  const busy = useRef(false)
  const channel = useRef<BroadcastChannel | null>(null)
  const expiry = usePermissionExpiry(view?.expires_at, refresh)
  const first = !conversation
  const initialMode = initial && generation === initial.generation ? initial.mode : 'standard'
  const mode = first ? initialMode : view?.effective
  const missing = (!!supported || value != null) && !view
  const failedCheck = failed || missing || view?.reason === 'policy_error' || !!expiry?.expired
  const changing = pending || modelSaving || (!!supported && fetching)
  const blocked = changing || failedCheck
  const readOnly = mode === 'read_only'
  const address =
    view && main && conversation
      ? { main, conversation_id: conversation, expected_revision: view.revision }
      : undefined
  const changed = useCallback(() => channel.current?.postMessage('refresh'), [])
  useEffect(() => {
    if (!supported) return
    const scope = currentOrgScope()
    const check = () => {
      if (isOrgScopeCurrent(scope) && document.visibilityState !== 'hidden') void refresh()
    }
    const bc =
      typeof BroadcastChannel !== 'undefined' ? new BroadcastChannel('moldy-main-settings') : null
    channel.current = bc
    if (bc)
      bc.onmessage = (event) => {
        if (event.data === 'refresh') check()
      }
    window.addEventListener('focus', check)
    document.addEventListener('visibilitychange', check)
    return () => {
      bc?.close()
      channel.current = null
      window.removeEventListener('focus', check)
      document.removeEventListener('visibilitychange', check)
    }
  }, [supported, refresh])
  useEffect(() => {
    if (!view?.model_busy || failedCheck || changing) return
    const scope = currentOrgScope()
    const timer = window.setTimeout(() => {
      if (isOrgScopeCurrent(scope) && document.visibilityState !== 'hidden') void refresh()
    }, 15000)
    return () => window.clearTimeout(timer)
  }, [view?.model_busy, failedCheck, changing, refresh])
  const conflict = useCallback(
    (code: string) => {
      setNotice(accessNotice(code))
      void refresh()
    },
    [refresh],
  )
  async function update(next: Mode, preview?: Preview) {
    if (
      !supported ||
      !view ||
      !mode ||
      next === mode ||
      busy.current ||
      pending ||
      modelSaving ||
      !view.options[next].enabled
    )
      return
    const raising = next === 'full' || (mode === 'read_only' && next === 'standard')
    if (raising && blocked) return
    if (first && next !== 'full') {
      setInitial({ generation, mode: next })
      setNotice(undefined)
      return
    }
    if (!address) return
    const scope = currentOrgScope()
    busy.current = true
    setPending(true)
    setNotice(undefined)
    try {
      if (next === 'full') {
        if (mode !== 'standard' || !view.eligible_actions.includes(actions[0])) return
        if (!preview) {
          const record = previewSchema.parse(
            await apiFetch('/api/moldy/access/preview', {
              method: 'POST',
              body: JSON.stringify({ ...address, action_ids: actions }),
            }),
          )
          if (!isOrgScopeCurrent(scope)) return
          if (
            record.revision !== address.expected_revision ||
            Date.parse(record.preview_expires_at) <= Date.now() ||
            Date.parse(record.expires_at) <= Date.now()
          ) {
            conflict('ACCESS_EXPIRED')
            return
          }
          return record
        }
        if (
          preview.revision !== address.expected_revision ||
          Date.parse(preview.preview_expires_at) <= Date.now()
        ) {
          conflict('ACCESS_EXPIRED')
          return
        }
      }
      const request_id = crypto.randomUUID()
      const result = z.object({ request_id: z.literal(request_id), access: state }).parse(
        await apiFetch('/api/moldy/access', {
          method: 'PUT',
          body: JSON.stringify({
            ...address,
            request_id,
            mode: next,
            ...(next === 'full' &&
              preview && { preview_id: preview.preview_id, action_ids: actions }),
          }),
        }),
      )
      if (!isOrgScopeCurrent(scope)) return
      changed()
      await refresh()
      if (isOrgScopeCurrent(scope))
        setNotice(result.access.effective === next ? 'saved' : 'changed')
    } catch (error) {
      if (isOrgScopeCurrent(scope)) {
        setNotice(accessNotice(error instanceof ApiError ? error.code : undefined))
        await refresh()
      }
    } finally {
      busy.current = false
      if (isOrgScopeCurrent(scope)) setPending(false)
    }
  }
  return {
    view,
    initialMode,
    mode,
    first,
    readOnly,
    supported: !!supported,
    blocked,
    changing,
    failedCheck,
    pending,
    modelSaving,
    setModelSaving,
    changed,
    update,
    conflict,
    notice,
    expiry,
    refresh,
    clear: () => setNotice(undefined),
  }
}

export type MainAccess = ReturnType<typeof useMainAccess>
