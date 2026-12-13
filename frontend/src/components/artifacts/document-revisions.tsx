'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ArtifactPreview } from '@/components/chat/artifacts/artifact-preview'
import {
  artifactKeys,
  listArtifactVersions,
  requestRevision,
  finishRevision,
  type RevisionMode,
  type RevisionProposal,
} from '@/lib/api/artifacts'
import { resolveImageUrl } from '@/lib/utils'
import type { ArtifactSummary } from '@/lib/types'

export function DocumentRevisions({
  current,
  onSaved,
}: {
  current: ArtifactSummary
  onSaved: (id: string) => void
}) {
  const t = useTranslations('artifacts.revision')
  const cache = useQueryClient()
  const [pin, setPin] = useState('')
  const [edit, setEdit] = useState(false)
  const [before, setBefore] = useState('')
  const [value, setValue] = useState('')
  const [proposal, setProposal] = useState<RevisionProposal | null>(null)
  const versions = useQuery({
    queryKey: ['artifacts', 'versions', current.id, current.version_id],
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
  const isOld = selected.version_id !== current.version_id
  const canEdit = current.extension === 'docx' || current.mime_type.startsWith('text/')
  return (
    <>
      {versions.data?.items.length && !versions.isError ? (
        <div className="mb-4 flex flex-col gap-2 border-b border-border pb-3">
          <div className="flex flex-wrap items-center gap-2">
            <select
              className="h-8 rounded-md border border-border bg-background px-2 text-sm"
              aria-label={t('version')}
              disabled={!!proposal || action.isPending}
              value={selected.version_id}
              onChange={(e) => {
                setPin(e.target.value)
                setEdit(false)
                action.reset()
              }}
            >
              {versions.data.items.map((v) => (
                <option key={v.version_id} value={v.version_id}>
                  {t('number', { number: v.version_number })}
                </option>
              ))}
            </select>
            {isOld ? (
              <a
                className="text-sm underline"
                download
                href={resolveImageUrl(selected.download_url) ?? undefined}
              >
                {t('download')}
              </a>
            ) : null}
            {!proposal ? (
              <>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={action.isPending}
                  onClick={() => action.mutate('copy')}
                >
                  {t('copy')}
                </Button>
                {isOld ? (
                  <Button
                    size="sm"
                    disabled={action.isPending}
                    onClick={() => action.mutate('restore')}
                  >
                    {t('restore')}
                  </Button>
                ) : canEdit ? (
                  <Button size="sm" variant="outline" onClick={() => setEdit(!edit)}>
                    {t('edit')}
                  </Button>
                ) : null}
              </>
            ) : null}
          </div>
          {edit && !proposal ? (
            <>
              <Input
                placeholder={t('before')}
                aria-label={t('before')}
                value={before}
                onChange={(e) => setBefore(e.target.value)}
              />
              <Input
                placeholder={t('after')}
                aria-label={t('after')}
                value={value}
                onChange={(e) => setValue(e.target.value)}
              />
              <Button
                size="sm"
                disabled={!before || before === value || action.isPending}
                onClick={() => action.mutate('edit')}
              >
                {t('review')}
              </Button>
            </>
          ) : null}
          {proposal ? (
            <div className="moldy-muted-panel flex flex-wrap items-center gap-2 p-3 text-sm">
              <strong>{t(proposal.mode)}</strong>
              {proposal.mode === 'edit' ? (
                <span className="break-all">
                  <del>{before}</del> → <ins>{value}</ins>
                </span>
              ) : null}
              <a
                className="underline"
                download={current.display_name}
                href={resolveImageUrl(proposal.preview_url) ?? undefined}
              >
                {t('inspect')}
              </a>
              <Button
                size="sm"
                disabled={action.isPending}
                onClick={() => action.mutate('confirm')}
              >
                {t('confirm')}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                disabled={action.isPending}
                onClick={() => action.mutate('cancel')}
              >
                {t('cancel')}
              </Button>
            </div>
          ) : null}
          {action.isError ? (
            <p role="alert" className="text-sm text-destructive">
              {t('error')}
            </p>
          ) : null}
        </div>
      ) : null}
      <ArtifactPreview key={selected.version_id} artifact={pin && !old ? null : selected} />
    </>
  )
}
