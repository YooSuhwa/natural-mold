import { useCallback } from 'react'
import { useTranslations } from 'next-intl'

const REASONS = [
  'private_address',
  'unknown_address',
  'redirected',
  'server_unreachable',
  'gateway_refused',
  'tools_too_large',
] as const

export function useConnectionFailureText() {
  const t = useTranslations('mcp.connectionFailure')
  return useCallback(
    (reason: string | null | undefined): string | null => {
      const known = REASONS.find((value) => value === reason)
      return known ? t(known) : null
    },
    [t],
  )
}
