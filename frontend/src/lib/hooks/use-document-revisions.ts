'use client'
import { useState } from 'react'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { documentKeys } from '@/lib/api/document-keys'
import type { ArtifactSummary } from '@/lib/types'
import {
  artifactKeys,
  listArtifactVersions,
  requestRevision,
  finishRevision,
  type RevisionMode,
  type RevisionProposal,
} from '@/lib/api/artifacts'

export function useDocumentRevisions(
  current: ArtifactSummary,
  pin: string,
  setPin: (id: string) => void,
  onSaved: (id: string) => void,
) {
  const cache = useQueryClient()
  const [edit, setEdit] = useState(false)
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
  const selected = old
    ? {
        ...current,
        ...old,
        display_name: old.original_filename,
        preview_url: `/api/artifacts/${current.id}/content?version_id=${old.version_id}`,
        download_url: `/api/artifacts/${current.id}/download?version_id=${old.version_id}`,
      }
    : current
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
          setValue('')
          await cache.invalidateQueries({ queryKey: artifactKeys.all })
          onSaved(saved.artifact_id)
        }
      } else {
        setProposal(await requestRevision(current, selected, mode, before, value))
      }
    },
  })
  return {
    edit,
    setEdit,
    before,
    setBefore,
    value,
    setValue,
    proposal,
    versions,
    old,
    selected,
    action,
  }
}
