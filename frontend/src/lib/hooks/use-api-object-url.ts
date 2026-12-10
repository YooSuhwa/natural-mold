'use client'

import { useEffect, useState } from 'react'

import { apiFetchBinary } from '@/lib/api/client'

export type ApiObjectUrlState =
  | { readonly status: 'idle' | 'loading'; readonly objectUrl: null }
  | { readonly status: 'ready'; readonly objectUrl: string }
  | { readonly status: 'error'; readonly objectUrl: null }

interface LoadedEntry {
  readonly url: string
  readonly state: ApiObjectUrlState
}

export function useApiObjectUrl(url: string | null): ApiObjectUrlState {
  const [entry, setEntry] = useState<LoadedEntry | null>(null)

  useEffect(() => {
    if (!url) return
    const controller = new AbortController()
    let objectUrl: string | null = null
    apiFetchBinary(url, controller.signal)
      .then((blob) => {
        if (controller.signal.aborted) return
        objectUrl = URL.createObjectURL(blob)
        setEntry({ url, state: { status: 'ready', objectUrl } })
      })
      .catch(() => {
        if (controller.signal.aborted) return
        setEntry({ url, state: { status: 'error', objectUrl: null } })
      })
    return () => {
      controller.abort()
      if (objectUrl) URL.revokeObjectURL(objectUrl)
    }
  }, [url])

  if (!url) return { status: 'idle', objectUrl: null }
  if (entry?.url !== url) return { status: 'loading', objectUrl: null }
  return entry.state
}

export async function downloadApiFile(
  url: string,
  filename: string,
  signal?: AbortSignal,
): Promise<void> {
  const blob = await apiFetchBinary(url, signal)
  signal?.throwIfAborted()
  const objectUrl = URL.createObjectURL(blob)
  try {
    const anchor = document.createElement('a')
    anchor.href = objectUrl
    anchor.download = filename
    anchor.rel = 'noopener'
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
  } finally {
    setTimeout(() => URL.revokeObjectURL(objectUrl), 0)
  }
}
