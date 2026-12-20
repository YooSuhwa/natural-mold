import { useEffect, useState } from 'react'
import { ApiError, apiFetch } from '@/lib/api/client'

type Load<T> = {
  key: string
  data?: T
  error?: number
  retry?: { path: string }
  retrying?: boolean
}

export function useReport<T>(path: string | null, identity: string, revision: number) {
  const key = JSON.stringify([identity, path, revision])
  const [state, setState] = useState<Load<T>>({ key })
  if (state.key !== key) setState({ key })
  const retry = state.key === key ? state.retry : undefined
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    const { signal } = controller
    apiFetch<T>(retry?.path ?? path, { signal, cache: 'no-store' })
      .then((data) => {
        if (!signal.aborted) setState({ key, data, retry })
      })
      .catch((error) => {
        if (!signal.aborted)
          setState({ key, retry, error: error instanceof ApiError ? error.status : 503 })
      })
    return () => controller.abort()
  }, [key, path, retry])

  function retryAt(asOf: string, scope: string) {
    if (!path || state.retrying) return
    const [endpoint, query] = path.split('?')
    const params = new URLSearchParams(query)
    params.set('as_of', asOf)
    params.set('scope', scope)
    setState({ ...state, retry: { path: endpoint + '?' + params }, retrying: true })
  }
  return { ...state, error: path === null ? 422 : state.error, retryAt }
}
