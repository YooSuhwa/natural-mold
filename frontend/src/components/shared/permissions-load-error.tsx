'use client'

import { ApiErrorState } from './api-error-state'

export function PermissionsLoadError({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  if (!error) return null
  return (
    <div className="mb-3">
      <ApiErrorState error={error} onRetry={onRetry} />
    </div>
  )
}
