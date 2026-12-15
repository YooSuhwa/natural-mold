'use client'
import { workingKey } from '@/lib/hooks/use-working-document'
import { useState, useRef } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useDocumentCapabilities } from '@/lib/chat/use-document-uploads'
import { apiFetch } from '@/lib/api/client'
import { editorFor } from '@/lib/api/document-editing'
import { readDocumentBytes } from '@/lib/api/document-source'
import { sha256 } from '@/lib/api/document-session'
import {
  artifactKeys,
  finishRevision,
  listArtifactVersions,
  type RevisionProposal,
} from '@/lib/api/artifacts'
import { conversationKeys } from '@/lib/hooks/use-conversations'
import type { ArtifactSummary } from '@/lib/types'

export type Field = {
  index: number
  value: string
} & (
  | {
      kind: 'picture'
      slide: number
      shape: number
      width: number
      height: number
      thumbnail: string
    }
  | {
      kind: 'paragraph'
      page: number
      role: 'headline' | 'summary' | 'insight' | 'decision' | 'caption' | 'body'
      limit: number
    }
  | { kind: 'pdf'; page: number }
  | { kind: 'cell'; page?: number; table: number; row: number; column: number }
  | { kind: 'word' | 'slide'; run: number; slide: number; role?: 'title' }
  | { kind: 'number'; sheet: string; address: string; label?: string }
  | { kind: 'total'; sheet: string }
  | {
      kind: 'alignment'
      table: number
      page: number
      label: string
      options: ('LEFT' | 'RIGHT' | 'CENTER')[]
    }
)
type Draft = { id: string; version_id: string; sha256: string; fields: Field[] }
export type Props = {
  artifact: ArtifactSummary
  target: string
  upload?: boolean
  onSaved?: (id: string, version: string, number: number) => void
}

export type Active = Pick<Props, 'target' | 'onSaved'> & { draft: Draft; title: string }
export function useOpenFields({ artifact, target, upload }: Props) {
  const flags = editorFor(useDocumentCapabilities(true).data, artifact.extension ?? '')
  const cache = useQueryClient()
  const copyKey = useRef<string | null>(null)
  async function open() {
    let selected = artifact
    const signal = new AbortController().signal
    if (upload) {
      const bytes = await readDocumentBytes(artifact, true, signal)
      copyKey.current ??= crypto.randomUUID()
      const copy = await apiFetch<{ artifact_id: string }>('/api/documents/working-copies', {
        method: 'POST',
        body: JSON.stringify({
          source_attachment_id: artifact.id,
          target_conversation_id: target,
          expected_sha256: await sha256(bytes),
          intent: 'resume',
          request_id: copyKey.current,
        }),
      })
      selected = (await listArtifactVersions(copy.artifact_id, signal)).current
      void cache.invalidateQueries({ queryKey: artifactKeys.all })
    }
    const result = await apiFetch<Omit<Draft, 'id'>>(
      `/api/artifacts/${selected.id}/edit-fields?version_id=${selected.version_id}`,
    )
    if (result.sha256 !== selected.sha256 || result.version_id !== selected.version_id)
      throw Error('Version mismatch')
    return { ...result, id: selected.id }
  }
  const action = useMutation({ mutationFn: open })
  return { action, flags }
}
export function useFieldDraft({ draft, target, onSaved, reset }: Active & { reset: () => void }) {
  const cache = useQueryClient()
  const key = useRef<string | null>(null)
  const [changes, setChanges] = useState<Record<number, string>>({})
  const [review, setReview] = useState<RevisionProposal | null>(null)
  const [picture, setPicture] = useState<{ index: number; png: string } | null>(null)
  const [invalidPicture, setInvalidPicture] = useState(false)
  const [reading, setReading] = useState(false)
  async function pickPicture(field: Extract<Field, { kind: 'picture' }>, file?: File) {
    key.current = null
    setPicture(null)
    setInvalidPicture(false)
    setChanges((prev) => ({ ...prev, [field.index]: field.value }))
    if (!file) return
    setReading(true)
    try {
      if (file.type !== 'image/png' || file.size > 512 * 1024) throw Error()
      const bytes = await file.arrayBuffer()
      const view = new DataView(bytes)
      if (
        view.getUint32(0) !== 0x89504e47 ||
        view.getUint32(4) !== 0x0d0a1a0a ||
        view.getUint32(16) !== field.width ||
        view.getUint32(20) !== field.height
      )
        throw Error()
      const digest = await sha256(bytes)
      if (digest === field.value) throw Error()
      const raw = new Uint8Array(bytes)
      let encoded = ''
      for (let i = 0; i < raw.length; i += 8192)
        encoded += String.fromCharCode(...raw.subarray(i, i + 8192))
      const png = btoa(encoded)
      setPicture({ index: field.index, png })
      setChanges((prev) => ({ ...prev, [field.index]: digest }))
    } catch {
      setInvalidPicture(true)
    } finally {
      setReading(false)
    }
  }
  const [discard, setDiscard] = useState(false)
  const edited = draft.fields.filter((f) => f.index in changes && f.value !== changes[f.index])
  const action = useMutation({
    mutationFn: async (op: 'review' | 'commit' | 'cancel') => {
      if (op === 'review') {
        key.current ??= crypto.randomUUID()
        const row = await apiFetch<RevisionProposal>(`/api/artifacts/${draft.id}/field-proposals`, {
          method: 'POST',
          body: JSON.stringify({
            base_version_id: draft.version_id,
            base_sha256: draft.sha256,
            request_id: key.current,
            changes: edited.map((f) => ({
              index: f.index,
              before: f.value,
              png: picture?.index === f.index ? picture.png : undefined,
              after: changes[f.index],
            })),
          }),
        })
        if (row.request_id !== key.current || row.base_version_id !== draft.version_id)
          throw Error('Incorrect review')
        setReview(row)
      } else if (review) {
        const result = await finishRevision(draft.id, review, op === 'commit')
        if (result) {
          await Promise.all([
            cache.invalidateQueries({ queryKey: artifactKeys.all }),
            cache.invalidateQueries({ queryKey: conversationKeys.files(target) }),
            cache.invalidateQueries({ queryKey: workingKey(target) }),
          ])
          onSaved?.(result.artifact_id, result.version_id, result.version_number)
          reset()
        } else {
          key.current = null
          setReview(null)
        }
      }
    },
  })
  const busy = action.isPending || reading
  return {
    action,
    key,
    changes,
    setChanges,
    review,
    picture,
    invalidPicture,
    pickPicture,
    discard,
    setDiscard,
    edited,
    busy,
  }
}
