import { useCallback } from 'react'
import { useTranslations } from 'next-intl'

const GATEWAY_REFUSALS = [
  'private_address',
  'unknown_address',
  'redirected',
  'server_unreachable',
  'gateway_refused',
] as const

export function useConnectionFailureText() {
  const t = useTranslations('mcp.connectionFailure')
  return useCallback(
    (reason: string | null | undefined): string | null => {
      const known = GATEWAY_REFUSALS.find((value) => value === reason)
      return known ? t(known) : null
    },
    [t],
  )
}
