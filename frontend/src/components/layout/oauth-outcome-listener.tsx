'use client'

import { useOAuthOutcome } from '@/lib/hooks/use-oauth-completion'

export function OAuthOutcomeListener() {
  useOAuthOutcome()
  return null
}
