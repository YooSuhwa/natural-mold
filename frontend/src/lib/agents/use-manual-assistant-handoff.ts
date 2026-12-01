'use client'

import { useCallback, useEffect, useRef } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useRouter } from 'next/navigation'
import { startManualAgentHandoff, type ManualAgentHandoffRequest } from '@/lib/api/assistant'
import { ApiError } from '@/lib/api/errors'
import { useSession } from '@/lib/auth/session'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { agentQueryKeys } from '@/lib/query-keys/agents'
import type { AgentCreateRequest } from '@/lib/types'

function storedDraft(key: string) {
  try {
    return sessionStorage.getItem(key)
  } catch {
    return null
  }
}

function remember(key: string, body: string | null) {
  try {
    if (body === null) sessionStorage.removeItem(key)
    else sessionStorage.setItem(key, body)
  } catch {
    return
  }
}

export function useManualAssistantHandoff(enabled: boolean) {
  const router = useRouter()
  const qc = useQueryClient()
  const { activeOrganization } = useActiveOrganization()
  const { data: user } = useSession()
  const key =
    enabled && activeOrganization && user
      ? `moldy:manual-assistant:${activeOrganization.id}:${user.id}`
      : null
  const draft = useRef<{ key: string; body: string } | null>(null)
  const reconnect = useRef<string | null>(null)
  const inFlight = useRef(false)
  const { mutateAsync, error, isError, isPending } = useMutation({
    mutationFn: startManualAgentHandoff,
  })

  const submit = useCallback(
    async (knownBody: string) => {
      if (!key || inFlight.current) return
      inFlight.current = true
      draft.current = { key, body: knownBody }
      remember(key, knownBody)
      const scope = currentOrgScope()
      try {
        const result = await mutateAsync(knownBody)
        if (!isOrgScopeCurrent(scope)) return
        remember(key, null)
        draft.current = null
        void qc.invalidateQueries({ queryKey: agentQueryKeys.all })
        router.replace(`/agents/${result.agent_id}/settings`)
      } catch (error) {
        if (isOrgScopeCurrent(scope) && error instanceof ApiError && error.status === 422) {
          remember(key, null)
          draft.current = null
        }
        throw error
      } finally {
        inFlight.current = false
      }
    },
    [key, mutateAsync, qc, router],
  )

  useEffect(() => {
    if (!key || reconnect.current === key) return
    reconnect.current = key
    const stored = storedDraft(key)
    if (stored) void submit(stored).catch(() => undefined)
  }, [key, submit])

  const start = (agent: AgentCreateRequest, content: string) => {
    if (!key) return Promise.reject(new Error('Missing assistant handoff scope'))
    const previous = draft.current?.key === key ? draft.current.body : storedDraft(key)
    const request: ManualAgentHandoffRequest = {
      client_request_id: crypto.randomUUID(),
      agent,
      content,
    }
    return submit(previous ?? JSON.stringify(request))
  }
  const retry = () => {
    if (key && draft.current?.key === key) void submit(draft.current.body).catch(() => undefined)
  }

  const canRetry = !!key && isError && !(error instanceof ApiError && error.status === 422)
  return { start, retry, isPending, canRetry }
}
