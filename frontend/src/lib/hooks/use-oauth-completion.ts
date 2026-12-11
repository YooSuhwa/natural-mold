'use client'

import { useCallback, useEffect, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'

import { API_BASE } from '@/lib/api/client'
import { navigateOpenedWindow, openNamedPopupWindow } from '@/lib/browser/window-open'
import { useStartOAuth2 } from '@/lib/hooks/use-credential-test'
import { credentialQueryKeys } from '@/lib/query-keys/credentials'
import { readinessQueryKeys } from '@/lib/query-keys/readiness'

export type OAuthCompletedMessage = {
  readonly type: 'moldy.oauth.completed'
  readonly credentialId?: string
}

export function isOAuthCompletedMessage(data: unknown): data is OAuthCompletedMessage {
  if (!data || typeof data !== 'object') return false
  if (!('type' in data) || data.type !== 'moldy.oauth.completed') return false
  if (!('credentialId' in data)) return true
  return typeof data.credentialId === 'string' || data.credentialId === undefined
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
}

export function useOAuthCompletion({
  credentialId,
  enabled = true,
  onCompleted,
}: OAuthCompletionOptions): void {
  const queryClient = useQueryClient()
  const onCompletedRef = useRef(onCompleted)
  useEffect(() => {
    onCompletedRef.current = onCompleted
  })

  useEffect(() => {
    if (!enabled) return
    function handleMessage(event: MessageEvent) {
      if (!isOAuthCompletedMessage(event.data)) return
      if (!allowedOrigins().has(event.origin)) return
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

export type OAuthAuthorizeResult = 'started' | 'blocked' | 'failed'

export interface OAuthAuthorizeOptions {
  /** A widened scope for a scope upgrade; sent as the OAuth start body. */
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
