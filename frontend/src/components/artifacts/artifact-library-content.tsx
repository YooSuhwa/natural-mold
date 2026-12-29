'use client'

import { useMemo, useState } from 'react'
import { DownloadIcon, FileIcon, StarIcon } from 'lucide-react'
import { useLocale } from 'next-intl'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { ArtifactPreview } from '@/components/chat/artifacts/artifact-preview'
import { DocumentRevisions } from './document-revisions'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { ArtifactLibraryFilters } from './artifact-library-filters'
import { ArtifactLibraryStatsView } from './artifact-library-stats'
import { useAgentSummaries } from '@/lib/hooks/use-agents'
import {
  useArtifactLibrary,
  useArtifactLibraryStats,
  useRecentArtifacts,
  useRecordArtifactOpened,
  useSetArtifactFavorite,
} from '@/lib/hooks/use-artifact-library'
import type { ArtifactKind, ArtifactSummary } from '@/lib/types'
import { cn, resolveImageUrl } from '@/lib/utils'
import { formatDisplayBytes, formatDisplayDateTime } from '@/lib/utils/display-format'

const ALL = 'all'

export function ArtifactLibraryContent() {
  const locale = useLocale()

  const t = useTranslations('artifacts')
  const tKinds = useTranslations('chat.rightRail.artifacts.kinds')
  const [q, setQ] = useState('')
  const [agentId, setAgentId] = useState(ALL)
  const [conversationId, setConversationId] = useState('')
  const [kind, setKind] = useState(ALL)
  const [favorite, setFavorite] = useState(ALL)
  const [pinned, setPinned] = useState<{ artifactId: string; versionId: string } | null>(null)
  const [openedId, setOpenedId] = useState<string | null>(null)
  const [opened, setOpened] = useState<ArtifactSummary | null>(null)
  const [viewed, setViewed] = useState<ArtifactSummary | null>(null)
  const { data: agents } = useAgentSummaries()
  const params = useMemo(
    () => ({
      q: q.trim() || null,
      agent_id: agentId === ALL ? null : agentId,
      conversation_id: conversationId.trim() || null,
      kind: kind === ALL ? null : (kind as ArtifactKind),
      favorite: favorite === 'favorite' ? true : null,
      limit: 50,
    }),
    [agentId, conversationId, favorite, kind, q],
  )
  const library = useArtifactLibrary(params)
  const stats = useArtifactLibraryStats()
  const recent = useRecentArtifacts(8)
  const favoriteMutation = useSetArtifactFavorite()
  const openedMutation = useRecordArtifactOpened()
  const items = library.data?.pages.flatMap((page) => page.items) ?? []
  const hasActiveFilters =
    q.trim() !== '' ||
    agentId !== ALL ||
    conversationId.trim() !== '' ||
    kind !== ALL ||
    favorite !== ALL
  const find = (id: string | null | undefined) =>
    items.find((item) => item.id === id) ??
    (hasActiveFilters ? undefined : recent.data?.find((item) => item.id === id))
  const selected =
    find(openedId) ??
    find(opened?.id) ??
    (openedId ? find(viewed?.id) : null) ??
    (library.isPending ? viewed : null) ??
    items[0] ??
    null
  if (selected !== viewed) setViewed(selected)
  if (selected && !openedId && !library.isFetching) setOpenedId(selected.id)
  if (selected && selected.id === openedId && selected !== opened) setOpened(selected)
  const hiddenFile =
    opened && opened.id !== selected?.id && !['audio', 'video'].includes(opened.artifact_kind)
      ? opened
      : null
  const pin = pinned && pinned.artifactId === selected?.id ? pinned.versionId : ''
  const download =
    selected && pin
      ? `/api/artifacts/${selected.id}/download?version_id=${encodeURIComponent(pin)}`
      : selected?.download_url
  function selectArtifact(artifact: ArtifactSummary) {
    setPinned(null)
    setOpenedId(artifact.id)
    openedMutation.mutate(artifact.id)
  }

  return (
    <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-5 overflow-y-auto p-6">
      <header className="space-y-1">
        <h1 className="text-2xl font-semibold text-foreground">{t('title')}</h1>
        <p className="text-sm text-muted-foreground">{t('description')}</p>
      </header>

      <ArtifactLibraryStatsView stats={stats.data} />

      <section className="moldy-panel space-y-4 p-4">
        <ArtifactLibraryFilters
          q={q}
          onQChange={setQ}
          agentId={agentId}
          onAgentIdChange={setAgentId}
          conversationId={conversationId}
          onConversationIdChange={setConversationId}
          kind={kind}
          onKindChange={setKind}
          favorite={favorite}
          onFavoriteChange={setFavorite}
          agents={agents}
        />
      </section>

      <div className="grid shrink-0 grid-cols-1 gap-5 xl:grid-cols-[minmax(360px,0.95fr)_minmax(420px,1.05fr)]">
        <section className="moldy-panel overflow-hidden xl:min-h-[420px]">
          <div className="moldy-panel-header flex items-center justify-between px-4 py-3">
            <h2 className="text-sm font-semibold text-foreground">{t('listTitle')}</h2>
            <span className="text-xs text-muted-foreground">
              {t('count', { count: items.length })}
            </span>
          </div>
          <div className="max-h-[640px] overflow-y-auto p-3">
            {library.isLoading ? (
              <div className="p-4 text-sm text-muted-foreground">{t('loading')}</div>
            ) : library.isError ? (
              <ApiErrorState error={library.error} onRetry={() => void library.refetch()} />
            ) : items.length === 0 ? (
              <div className="moldy-muted-panel px-4 py-8 text-center text-sm text-muted-foreground">
                {t('empty')}
              </div>
            ) : (
              <div className="space-y-2">
                {items.map((artifact) => {
                  const active = selected?.id === artifact.id
                  return (
                    <button
                      key={artifact.id}
                      type="button"
                      className={cn(
                        'moldy-card flex w-full items-center gap-3 p-3 text-left hover:bg-accent',
                        active && 'border-primary bg-accent',
                      )}
                      onClick={() => selectArtifact(artifact)}
                    >
                      <FileIcon className="size-4 shrink-0 text-muted-foreground" />
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-sm font-medium text-foreground">
                          {artifact.display_name}
                        </span>
                        <span className="block truncate text-xs text-muted-foreground">
                          {artifact.agent_name ?? artifact.conversation_title ?? artifact.path}
                        </span>
                      </span>
                      <span className="flex shrink-0 flex-col items-end gap-1">
                        <Badge variant="outline">{tKinds(artifact.artifact_kind)}</Badge>
                        <span className="text-xs text-muted-foreground">
                          {formatDisplayBytes(artifact.size_bytes)}
                        </span>
                      </span>
                    </button>
                  )
                })}
                {library.hasNextPage ? (
                  <div className="pt-2">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      className="w-full"
                      disabled={library.isFetchingNextPage}
                      onClick={() => void library.fetchNextPage()}
                    >
                      {library.isFetchingNextPage ? t('loadingMore') : t('loadMore')}
                    </Button>
                  </div>
                ) : null}
              </div>
            )}
          </div>
        </section>

        <section className="moldy-panel min-h-[420px] overflow-hidden">
          <div className="moldy-panel-header flex items-center justify-between gap-3 px-4 py-3">
            <div className="min-w-0">
              <h2 className="truncate text-sm font-semibold text-foreground">
                {selected?.display_name ?? t('previewTitle')}
              </h2>
              {selected ? (
                <p className="truncate text-xs text-muted-foreground">
                  {formatDisplayDateTime(selected.updated_at, { locale })}
                </p>
              ) : null}
            </div>
            {selected ? (
              <div className="flex shrink-0 items-center gap-1">
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={t(selected.is_favorite ? 'unfavorite' : 'favorite')}
                  onClick={() =>
                    favoriteMutation.mutate({
                      artifactId: selected.id,
                      isFavorite: !selected.is_favorite,
                    })
                  }
                >
                  <StarIcon
                    className={cn('size-4', selected.is_favorite && 'moldy-favorite-icon')}
                  />
                </Button>
                <Button
                  variant="ghost"
                  size="icon-sm"
                  aria-label={t('download')}
                  render={
                    <a
                      aria-label={t('download')}
                      href={resolveImageUrl(download) ?? download}
                      download
                    />
                  }
                >
                  <DownloadIcon className="size-4" />
                </Button>
              </div>
            ) : null}
          </div>
          {[hiddenFile, selected].map(
            (file) =>
              file && (
                <div
                  key={file.id}
                  hidden={file !== selected}
                  className="max-h-[680px] overflow-y-auto p-4"
                  onClickCapture={() => setOpenedId(file.id)}
                  onChangeCapture={() => setOpenedId(file.id)}
                >
                  <DocumentRevisions
                    current={file}
                    pin={pinned?.artifactId === file.id ? pinned.versionId : ''}
                    setPin={(versionId) =>
                      setPinned(
                        versionId && versionId !== file.version_id
                          ? { artifactId: file.id, versionId }
                          : null,
                      )
                    }
                    onSaved={setOpenedId}
                  />
                </div>
              ),
          )}
          {!selected && (
            <div className="p-4">
              <ArtifactPreview artifact={null} />
            </div>
          )}
        </section>
      </div>

      {recent.data && recent.data.length > 0 ? (
        <section className="space-y-2">
          <h2 className="text-sm font-semibold text-foreground">{t('recentTitle')}</h2>
          <div className="grid gap-2 md:grid-cols-4">
            {recent.data.map((artifact) => (
              <button
                key={artifact.id}
                type="button"
                className="moldy-card flex items-center gap-2 p-3 text-left hover:bg-accent"
                onClick={() => selectArtifact(artifact)}
              >
                <FileIcon className="size-4 shrink-0 text-muted-foreground" />
                <span className="min-w-0">
                  <span className="block truncate text-sm font-medium">
                    {artifact.display_name}
                  </span>
                  <span className="block truncate text-xs text-muted-foreground">
                    {tKinds(artifact.artifact_kind)}
                  </span>
                </span>
              </button>
            ))}
          </div>
        </section>
      ) : null}
    </div>
  )
}
