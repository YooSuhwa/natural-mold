'use client'
import { workingKey } from '@/lib/hooks/use-working-document'
import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { documentKeys } from '@/lib/api/document-keys'
import type { ArtifactSummary } from '@/lib/types'
import {
  artifactKeys,
  listArtifactVersions,
  getRevisionFields,
  requestRevision,
  finishRevision,
  type VersionResult,
  type RevisionMode,
  type RevisionProposal,
} from '@/lib/api/artifacts'

export function versionSummary(current: ArtifactSummary, old: VersionResult) {
  return {
    ...current,
    ...old,
    display_name: old.original_filename,
    preview_url: `/api/artifacts/${current.id}/content?version_id=${old.version_id}`,
    download_url: `/api/artifacts/${current.id}/download?version_id=${old.version_id}`,
  }
}

export function useDocumentRevisions(
  current: ArtifactSummary,
  pin: string,
  setPin: (id: string) => void,
  onSaved: (id: string, version: string, number: number) => void,
  targetConversationId?: string,
) {
  const cache = useQueryClient()
  const [edit, setEdit] = useState(false)
  const [fieldPath, setFieldPath] = useState('')
  const fields = useQuery({
    queryKey: documentKeys.versions(current.id, current.version_id, 'fields'),
    enabled: edit && current.extension === 'docx' && !!current.version_id,
    queryFn: ({ signal }) => getRevisionFields(current.id, current.version_id, signal),
    retry: false,
    gcTime: 0,
  })
  const [before, setBefore] = useState('')
  const [value, setValue] = useState('')
  const [proposal, setProposal] = useState<RevisionProposal | null>(null)
  const versions = useQuery({
    queryKey: documentKeys.versions(current.id, current.version_id, 'viewer'),
    queryFn: ({ signal }) => listArtifactVersions(current.id, signal),
    retry: false,
    gcTime: 0,
  })
  const old = versions.data?.items.find((v) => v.version_id === pin)
  const selected = old ? versionSummary(current, old) : current
  const action = useMutation({
    mutationFn: async (mode: RevisionMode | 'confirm' | 'cancel') => {
      if (mode === 'confirm' || mode === 'cancel') {
        if (!proposal) return
        const saved = await finishRevision(current.id, proposal, mode === 'confirm')
        setProposal(null)
        setEdit(false)
        if (saved) {
          setPin('')
          setBefore('')
          setFieldPath('')
          setValue('')
          await Promise.all([
            cache.invalidateQueries({ queryKey: artifactKeys.all }),
            cache.invalidateQueries({
              queryKey: workingKey(targetConversationId ?? current.conversation_id),
            }),
          ])
          onSaved(saved.artifact_id, saved.version_id, saved.version_number)
        }
      } else {
        setProposal(
          await requestRevision(
            current,
            selected,
            mode,
            before,
            value,
            fieldPath,
            targetConversationId,
          ),
        )
      }
    },
  })
  return {
    edit,
    setEdit,
    before,
    setBefore,
    fields,
    fieldPath,
    setFieldPath,
    value,
    setValue,
    proposal,
    versions,
    old,
    selected,
    action,
  }
}
