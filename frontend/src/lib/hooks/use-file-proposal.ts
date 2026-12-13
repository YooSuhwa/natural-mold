'use client'
import { workingKey } from '@/lib/hooks/use-working-document'

import { useEffect, useLayoutEffect, useRef, useState, type RefObject } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  artifactKeys,
  finishRevision,
  listArtifactVersions,
  type RevisionProposal,
} from '@/lib/api/artifacts'
import { apiUpload, ApiError } from '@/lib/api/client'
import { type EditorEvent, EDITOR_PROTOCOL } from '@/lib/api/document-editing'
import { type OpenDocument, sha256 } from '@/lib/api/document-session'
import { conversationKeys } from '@/lib/hooks/use-conversations'
import type { ArtifactSummary } from '@/lib/types'

type Result = (RevisionProposal & { status: 'ready' | 'committed' }) | { status: 'unchanged' }
type Export = { request: string; resolve: (value: string) => void; reject: () => void }
type Review = { proposal: RevisionProposal; text: string }

export function useFileProposal(
  current: OpenDocument,
  port: RefObject<MessagePort | null>,
  saved: (latest: ArtifactSummary) => void,
) {
  const cache = useQueryClient()
  const { artifact, session, source, target } = current
  const [review, setReview] = useState<Review | null>(null)
  const pending = useRef<Export | null>(null)
  const retry = useRef<{ digest: string; request: string } | null>(null)
  const submit = useRef<() => void>(() => {})
  const busy = useRef(false)
  useEffect(() => () => pending.current?.reject(), [])
  async function refresh() {
    const page = await listArtifactVersions(artifact.id, new AbortController().signal)
    await Promise.all([
      cache.invalidateQueries({ queryKey: artifactKeys.all }),
      cache.invalidateQueries({ queryKey: conversationKeys.files(target) }),
      cache.invalidateQueries({ queryKey: workingKey(target) }),
    ])
    saved(page.current)
  }
  async function propose() {
    const text = await new Promise<string>((resolve, reject) => {
      const request = crypto.randomUUID()
      const timeout = setTimeout(() => reject(Error('Editor timeout')), 10000)
      pending.current = {
        request,
        resolve: (value) => {
          clearTimeout(timeout)
          resolve(value)
        },
        reject: () => {
          clearTimeout(timeout)
          reject(Error('Closed'))
        },
      }
      port.current?.postMessage({
        protocol: EDITOR_PROTOCOL,
        type: 'EXPORT',
        session_id: session.session_id,
        request_id: request,
      })
    })
    const bytes = source.encode(text)
    const digest = await sha256(bytes.buffer)
    if (retry.current?.digest !== digest) retry.current = { digest, request: crypto.randomUUID() }
    const form = new FormData()
    form.set(
      'meta',
      JSON.stringify({
        session_id: session.session_id,
        request_id: retry.current.request,
        operation: 'direct_edit',
        target_conversation_id: target,
        base_version_id: artifact.version_id,
        base_sha256: artifact.sha256,
        file_sha256: digest,
      }),
    )
    form.set('file', new Blob([bytes], { type: artifact.mime_type }), artifact.display_name)
    const result = await apiUpload<Result>(
      '/api/artifacts/' + artifact.id + '/file-proposals',
      form,
    )
    if (result.status === 'unchanged' || result.status === 'committed') return refresh()
    if (
      result.digest !== digest ||
      result.request_id !== retry.current.request ||
      result.base_version_id !== artifact.version_id
    )
      throw Error('Invalid proposal')
    setReview({ proposal: result, text })
  }
  const action = useMutation({
    retry: false,
    mutationFn: async (mode: 'review' | 'confirm' | 'cancel') => {
      try {
        if (mode === 'review') return await propose()
        if (!review) return
        const result = await finishRevision(artifact.id, review.proposal, mode === 'confirm')
        if (result) return await refresh()
        retry.current = null
        setReview(null)
      } finally {
        pending.current = null
        busy.current = false
      }
    },
  })
  function run(mode: 'review' | 'confirm' | 'cancel') {
    if (busy.current || !!review === (mode === 'review')) return
    busy.current = true
    action.mutate(mode)
  }
  useLayoutEffect(() => {
    submit.current = () => run('review')
  })
  function receive(event: EditorEvent) {
    if (event.type === 'SAVE') submit.current()
    if (event.type === 'EXPORT_RESULT' && pending.current?.request === event.request_id)
      pending.current.resolve(event.payload)
  }
  const error = action.error instanceof ApiError ? action.error.status : undefined
  return {
    review,
    receive,
    run,
    isPending: action.isPending,
    error: action.isError
      ? error === 409
        ? 'conflict'
        : error === 410
          ? 'expired'
          : error === 413
            ? 'tooLarge'
            : 'saveFailed'
      : null,
  }
}
