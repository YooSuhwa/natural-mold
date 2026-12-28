'use client'

import { useCallback, useEffect, useRef } from 'react'
import { useQueryClient, type QueryClient } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { API_BASE } from '@/lib/api/client'
import { mcpApi } from '@/lib/api/mcp'
import { navigateOpenedWindow, openNamedPopupWindow } from '@/lib/browser/window-open'
import { useStartOAuth2 } from '@/lib/hooks/use-credential-test'
import { credentialQueryKeys } from '@/lib/query-keys/credentials'
import { mcpServerQueryKeys } from '@/lib/query-keys/mcp-servers'
import { readinessQueryKeys } from '@/lib/query-keys/readiness'

export type OAuthCompletedMessage = {
  readonly type: 'moldy.oauth.completed'
  readonly credentialId?: string
}

export function isOAuthCompletedMessage(data: unknown): data is OAuthCompletedMessage {
  if (!data || typeof data !== 'object') return false
  if (!('type' in data) || data.type !== 'moldy.oauth.completed') return false
  if ('connectionId' in data && (!('credentialId' in data) || !data.credentialId)) return false
  if (!('credentialId' in data)) return true
  return typeof data.credentialId === 'string' || data.credentialId === undefined
}

type OAuthFailedMessage = {
  readonly type: 'moldy.oauth.failed'
  readonly credentialId: string
  readonly reason: string
}

function isOAuthFailedMessage(data: unknown): data is OAuthFailedMessage {
  if (!data || typeof data !== 'object') return false
  if (!('type' in data) || data.type !== 'moldy.oauth.failed') return false
  if (!('credentialId' in data) || typeof data.credentialId !== 'string') return false
  return 'reason' in data && typeof data.reason === 'string'
}

async function importToolsOfServersSavedBeforeSignIn(
  queryClient: QueryClient,
  credentialId: string,
): Promise<void> {
  const servers = await mcpApi.list()
  const connected = servers.filter((server) => server.credential_id === credentialId)
  if (connected.length === 0) return
  await Promise.allSettled(connected.map((server) => mcpApi.discover(server.id)))
  await Promise.all([
    queryClient.invalidateQueries({ queryKey: mcpServerQueryKeys.all }),
    queryClient.invalidateQueries({ queryKey: mcpServerQueryKeys.allTools }),
    queryClient.invalidateQueries({ queryKey: readinessQueryKeys.all }),
  ])
}

function allowedOrigins(): Set<string> {
  const origins = new Set([window.location.origin])
  if (URL.canParse(API_BASE)) origins.add(new URL(API_BASE).origin)
  return origins
}

export interface OAuthCompletionOptions {
  readonly credentialId: string | null
  readonly enabled?: boolean
  readonly onCompleted: (credentialId: string | null) => void
  readonly onFailed?: () => void
}

export function useOAuthCompletion({
  credentialId,
  enabled = true,
  onCompleted,
  onFailed,
}: OAuthCompletionOptions): void {
  const queryClient = useQueryClient()
  const onCompletedRef = useRef(onCompleted)
  const onFailedRef = useRef(onFailed)
  useEffect(() => {
    onCompletedRef.current = onCompleted
    onFailedRef.current = onFailed
  })

  useEffect(() => {
    if (!enabled) return
    function handleMessage(event: MessageEvent) {
      if (!allowedOrigins().has(event.origin)) return
      if (isOAuthFailedMessage(event.data)) {
        if (credentialId && event.data.credentialId !== credentialId) return
        onFailedRef.current?.()
        return
      }
      if (!isOAuthCompletedMessage(event.data)) return
      const completedId = event.data.credentialId ?? null
      if (completedId && credentialId && completedId !== credentialId) return
      void queryClient.invalidateQueries({ queryKey: credentialQueryKeys.all })
      if (completedId) {
        void queryClient.invalidateQueries({ queryKey: credentialQueryKeys.detail(completedId) })
      }
      void queryClient.invalidateQueries({ queryKey: readinessQueryKeys.all })
      onCompletedRef.current(completedId ?? credentialId)
    }
    window.addEventListener('message', handleMessage)
    return () => window.removeEventListener('message', handleMessage)
  }, [credentialId, enabled, queryClient])
}

export function useOAuthOutcome(): void {
  const t = useTranslations('common.oauth')
  const queryClient = useQueryClient()
  useEffect(() => {
    function handleMessage(event: MessageEvent) {
      if (!allowedOrigins().has(event.origin)) return
      if (isOAuthFailedMessage(event.data)) {
        toast.error(t(event.data.reason === 'access_denied' ? 'cancelled' : 'failed'))
      } else if (isOAuthCompletedMessage(event.data) && event.data.credentialId) {
        void importToolsOfServersSavedBeforeSignIn(queryClient, event.data.credentialId).catch(
          () => undefined,
        )
      }
    }
    window.addEventListener('message', handleMessage)
    return () => window.removeEventListener('message', handleMessage)
  }, [queryClient, t])
}

export type OAuthAuthorizeResult = 'started' | 'blocked' | 'failed'

export interface OAuthAuthorizeOptions {
  readonly scope?: string | null
}

export function openOAuthPopup(): Window | null {
  return openNamedPopupWindow('moldy-oauth', 'popup,width=560,height=760')
}

export function useOAuthAuthorize() {
  const { mutateAsync, isPending } = useStartOAuth2()
  const authorize = useCallback(
    async (
      credentialId: string,
      openedPopup?: Window | null,
      canContinue?: () => boolean,
      options?: OAuthAuthorizeOptions,
    ): Promise<OAuthAuthorizeResult> => {
      if (canContinue?.() === false) return 'failed'
      const popup = openedPopup === undefined ? openOAuthPopup() : openedPopup
      if (!popup) return 'blocked'
      try {
        const { authorization_url: url } = await mutateAsync(
          options?.scope ? { id: credentialId, scope: options.scope } : credentialId,
        )
        if (canContinue?.() === false) return 'failed'
        if (!navigateOpenedWindow(popup, url)) {
          popup.close()
          return 'failed'
        }
        popup.focus()
        return 'started'
      } catch {
        if (canContinue?.() !== false) popup.close()
        return 'failed'
      }
    },
    [mutateAsync],
  )
  return { authorize, starting: isPending }
}
