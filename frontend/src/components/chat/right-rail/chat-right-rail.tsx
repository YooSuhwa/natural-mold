'use client'

import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type CSSProperties,
} from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useAtom, useSetAtom } from 'jotai'
import { useTranslations } from 'next-intl'
import { toolResultTitle } from '@/lib/display/tool-labels'
import {
  CheckIcon,
  CodeIcon,
  CopyIcon,
  DownloadIcon,
  EyeIcon,
  ListIcon,
  Maximize2Icon,
  Minimize2Icon,
  MoreHorizontalIcon,
  RefreshCcwIcon,
  StarIcon,
  XIcon,
} from 'lucide-react'
import { Button } from '@/components/ui/button'
import { HorizontalResizeHandle } from '@/components/shared/horizontal-resize-handle'
import { canShowArtifactSource } from '@/components/chat/artifacts/source-capabilities'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { artifactKeys } from '@/lib/api/artifacts'
import { useDocumentCopy } from '@/lib/hooks/use-document-copy'
import { useSetArtifactFavorite } from '@/lib/hooks/use-artifact-library'
import { cn, resolveImageUrl } from '@/lib/utils'
import { useRailArtifact } from '@/lib/hooks/use-rail-artifact'
import {
  chatRightRailAtom,
  chatRightRailWidthAtom,
  narrowRailViewport,
  isNarrowRailViewport,
  CHAT_MIN_WIDTH_PX,
  clampRightRailWidth,
  RIGHT_RAIL_COLLAPSE_THRESHOLD_PX,
  RIGHT_RAIL_WIDTH_DEFAULT_PX,
  RIGHT_RAIL_WIDTH_MAX_PX,
  RIGHT_RAIL_WIDTH_MIN_PX,
  type ArtifactsPayload,
  type RightRailState,
} from '@/lib/stores/chat-right-rail'
import type { ArtifactSummary } from '@/lib/types'
import { SubagentPanelContent } from './subagent-panel-content'
import { ToolResultPanelContent } from './tool-result-panel-content'
import { OutlinePanelContent } from './outline-panel-content'
import { DocumentEditorHost } from '@/components/artifacts/document-panel'
import { PreviewApprovalNotice } from '../approval-navigation'
import { ArtifactPanelContent } from './artifact-panel-content'

interface Props {
  className?: string
  conversationId?: string | null
}

function conversationIdForState(state: RightRailState): string | null | undefined {
  if (state.mode === 'subagent') return state.subagent.conversationId
  if (state.mode === 'tool-result') return state.toolResult.conversationId
  if (state.mode === 'outline') return state.outline.conversationId
  if (state.mode === 'artifacts') return state.artifacts.conversationId
  return undefined
}

function listenViewport(notify: () => void) {
  const media = window.matchMedia(narrowRailViewport)
  media.addEventListener('change', notify)
  return () => media.removeEventListener('change', notify)
}
const initialViewport = () => false

export function ChatRightRail({ className, conversationId }: Props) {
  const t = useTranslations('chat.rightRail')
  const [state, setState] = useAtom(chatRightRailAtom)
  const [storedWidth, setStoredWidth] = useAtom(chatRightRailWidthAtom)
  const [previewWidth, setPreviewWidth] = useState<number | null>(null)
  const rightRailRef = useRef<HTMLElement>(null)
  const [splitParentWidth, setSplitParentWidth] = useState<number | null>(null)
  const stateConversationId = conversationIdForState(state)
  const isStaleConversation =
    state.mode !== 'none' &&
    conversationId !== undefined &&
    stateConversationId !== undefined &&
    stateConversationId !== null &&
    stateConversationId !== conversationId
  const isOpen = state.mode !== 'none' && !isStaleConversation
  const narrow = useSyncExternalStore(listenViewport, isNarrowRailViewport, initialViewport)
  const isInlineRailAvailable =
    (state.mode !== 'artifacts' || !narrow) &&
    (splitParentWidth === null || splitParentWidth >= RIGHT_RAIL_WIDTH_MIN_PX + CHAT_MIN_WIDTH_PX)
  const maxWidth = clampRightRailWidth(RIGHT_RAIL_WIDTH_MAX_PX, splitParentWidth ?? undefined)
  const stableWidth = clampRightRailWidth(storedWidth, splitParentWidth ?? undefined)
  const wide = state.mode === 'artifacts' && state.artifacts.wide && state.artifacts.view !== 'list'
  const effectiveWidth =
    !isOpen || !isInlineRailAvailable
      ? 0
      : wide && splitParentWidth
        ? Math.min(1280, splitParentWidth - CHAT_MIN_WIDTH_PX)
        : Math.min(previewWidth ?? stableWidth, maxWidth)
  const isCollapsePreview = previewWidth !== null && previewWidth < RIGHT_RAIL_COLLAPSE_THRESHOLD_PX
  const overlay = state.mode === 'artifacts' && isOpen && !isInlineRailAvailable
  const rightRailStyle = useMemo<CSSProperties & { '--chat-right-rail-width': string }>(
    () => ({
      '--chat-right-rail-width': `${effectiveWidth}px`,
      width: overlay ? undefined : isOpen ? 'var(--chat-right-rail-width)' : 0,
    }),
    [effectiveWidth, isOpen, overlay],
  )

  const previewRightRailWidth = useCallback(
    (width: number) => {
      const nextWidth = Number.isFinite(width) ? Math.min(Math.max(width, 0), maxWidth) : 0
      setPreviewWidth(nextWidth)
    },
    [maxWidth],
  )

  const commitRightRailWidth = useCallback(
    (width: number) => {
      const nextWidth = clampRightRailWidth(width, splitParentWidth ?? undefined)
      setPreviewWidth(null)
      setStoredWidth(nextWidth)
    },
    [setStoredWidth, splitParentWidth],
  )

  const closeRightRail = useCallback(() => {
    setPreviewWidth(null)
    setState({ mode: 'none' })
  }, [setState])
  const cancelRightRailPreview = useCallback(() => {
    setPreviewWidth(null)
  }, [])

  useEffect(() => {
    if (isStaleConversation) {
      setState({ mode: 'none' })
    }
  }, [isStaleConversation, setState])

  useEffect(() => {
    const splitParent = rightRailRef.current?.parentElement
    if (!splitParent || typeof ResizeObserver === 'undefined') return

    const updateSplitParentWidth = () => {
      const width = splitParent.getBoundingClientRect().width
      if (width <= 0) return
      setSplitParentWidth((previousWidth) => (previousWidth === width ? previousWidth : width))
    }
    const observer = new ResizeObserver(updateSplitParentWidth)

    updateSplitParentWidth()
    observer.observe(splitParent)
    return () => observer.disconnect()
  }, [])

  return (
    <DocumentEditorHost key={conversationId ?? stateConversationId}>
      <aside
        ref={rightRailRef}
        data-slot="chat-right-rail"
        data-collapse-preview={isCollapsePreview ? 'true' : undefined}
        className={cn(
          overlay
            ? 'fixed inset-0 z-40'
            : 'relative hidden shrink-0 overflow-hidden bg-muted/30 transition-[width] duration-200',
          isInlineRailAvailable && 'xl:block',
          className,
        )}
        style={rightRailStyle}
        aria-hidden={!overlay && (!isOpen || !isInlineRailAvailable)}
      >
        {isOpen && isInlineRailAvailable && !wide ? (
          <HorizontalResizeHandle
            ariaLabel={t('resizePanel')}
            className="absolute inset-y-0 left-0 z-20 hidden xl:flex"
            collapsedValueText={t('collapsedPanel')}
            collapseThreshold={RIGHT_RAIL_COLLAPSE_THRESHOLD_PX}
            maxWidth={maxWidth}
            minWidth={RIGHT_RAIL_WIDTH_MIN_PX}
            onCancelPreview={cancelRightRailPreview}
            onCollapse={closeRightRail}
            onCommitWidth={commitRightRailWidth}
            onPreviewWidth={previewRightRailWidth}
            onReset={() => commitRightRailWidth(RIGHT_RAIL_WIDTH_DEFAULT_PX)}
            side="right"
            variantClassName="moldy-right-rail-resize-handle"
            width={effectiveWidth}
          />
        ) : null}
        {isOpen && (isInlineRailAvailable || overlay) ? (
          <div
            role={overlay ? 'dialog' : undefined}
            aria-modal={overlay || undefined}
            className="h-full w-full"
          >
            <div
              className={overlay ? 'moldy-artifact-mobile-layer absolute inset-0' : 'h-full w-full'}
            >
              <RailFrame
                overlay={overlay}
                state={state}
                className="h-full w-full"
                onClose={closeRightRail}
              />
            </div>
          </div>
        ) : null}
      </aside>

      {isOpen && state.mode !== 'artifacts' ? (
        <div
          className={cn('fixed inset-0 z-40', isInlineRailAvailable && 'xl:hidden')}
          role="dialog"
          aria-modal="true"
        >
          <button
            type="button"
            aria-label={t('closePanel')}
            className="absolute inset-0 bg-background/60 backdrop-blur-sm"
            onClick={closeRightRail}
          />
          <div className="moldy-side-panel moldy-right-rail-mobile absolute inset-y-0 right-0">
            <RailFrame state={state} className="h-full w-full" onClose={closeRightRail} />
          </div>
        </div>
      ) : null}
    </DocumentEditorHost>
  )
}

interface RailFrameProps {
  overlay?: boolean
  state: RightRailState
  className?: string
  onClose: () => void
}

function RailFrame({ overlay, state, className, onClose }: RailFrameProps) {
  const t = useTranslations('chat.rightRail')
  const catalog = useTranslations('tool.catalog')
  const selectedArtifact = useRailArtifact(state.mode === 'artifacts' ? state.artifacts : undefined)
  const artifactView =
    state.mode === 'artifacts'
      ? (state.artifacts.view ?? (state.artifacts.selectedArtifactId ? 'preview' : 'list'))
      : null
  const title =
    state.mode === 'artifacts'
      ? selectedArtifact && artifactView === 'preview'
        ? selectedArtifact.display_name
        : t('artifacts.title')
      : state.mode === 'subagent'
        ? state.subagent.conversationId
          ? t('managedChildTitle')
          : state.subagent.agentName || t('agent')
        : state.mode === 'tool-result'
          ? toolResultTitle(state.toolResult, catalog)
          : state.mode === 'outline'
            ? t('outline')
            : ''

  return (
    <div data-slot="chat-right-rail-frame" className={cn('flex h-full flex-col', className)}>
      {state.mode === 'artifacts' && selectedArtifact && artifactView === 'preview' ? (
        <ArtifactViewerHeader
          artifact={selectedArtifact}
          payload={state.artifacts}
          title={title}
          onClose={onClose}
        />
      ) : state.mode === 'artifacts' ? (
        <header className="flex shrink-0 items-center gap-2 border-b border-border/60 px-3 py-2.5">
          <Button
            variant="ghost"
            size="icon-sm"
            className="xl:hidden"
            onClick={onClose}
            aria-label={t('closePanel')}
          >
            <XIcon className="size-4" />
          </Button>
          <h2 className="min-w-0 flex-1 truncate text-sm font-semibold text-foreground">{title}</h2>
          <Button
            variant="ghost"
            size="icon-sm"
            className="hidden xl:inline-flex"
            onClick={onClose}
            aria-label={t('closePanel')}
          >
            <XIcon className="size-4" />
          </Button>
        </header>
      ) : (
        <header className="flex shrink-0 items-center justify-between border-b border-border/60 px-4 py-3">
          <h2 className="truncate text-sm font-semibold text-foreground">{title}</h2>
          <Button variant="ghost" size="icon-sm" onClick={onClose} aria-label={t('closePanel')}>
            <XIcon className="size-4" />
          </Button>
        </header>
      )}
      {overlay && state.mode === 'artifacts' && (
        <PreviewApprovalNotice conversationId={state.artifacts.conversationId} onClose={onClose} />
      )}
      <div data-slot="chat-right-rail-scroll" className="flex-1 overflow-y-auto px-4 py-4">
        {state.mode === 'subagent' ? <SubagentPanelContent payload={state.subagent} /> : null}
        {state.mode === 'tool-result' ? (
          <ToolResultPanelContent payload={state.toolResult} />
        ) : null}
        {state.mode === 'outline' ? <OutlinePanelContent payload={state.outline} /> : null}
        {state.mode === 'artifacts' ? <ArtifactPanelContent payload={state.artifacts} /> : null}
      </div>
    </div>
  )
}

function downloadArtifact(artifact: ArtifactSummary): void {
  const href = resolveImageUrl(artifact.download_url) ?? artifact.download_url
  const link = document.createElement('a')
  link.href = href
  link.download = artifact.display_name
  link.rel = 'noopener'
  document.body.append(link)
  link.click()
  link.remove()
}

interface ArtifactViewerHeaderProps {
  artifact: ArtifactSummary
  payload: ArtifactsPayload
  title: string
  onClose: () => void
}

function ArtifactViewerHeader({ artifact, payload, title, onClose }: ArtifactViewerHeaderProps) {
  const t = useTranslations('chat.rightRail')
  const tArtifacts = useTranslations('chat.rightRail.artifacts')
  const setRightRail = useSetAtom(chatRightRailAtom)
  const favoriteMutation = useSetArtifactFavorite()
  const queryClient = useQueryClient()
  const { copy, copying, copied } = useDocumentCopy(artifact, false)
  const previewMode = payload.previewMode ?? 'preview'
  const canShowSource = canShowArtifactSource(artifact)

  const setPreviewMode = useCallback(
    (mode: 'preview' | 'code') => {
      setRightRail({
        mode: 'artifacts',
        artifacts: {
          ...payload,
          selectedArtifactId: artifact.id,
          view: 'preview',
          previewMode: mode,
        },
      })
    },
    [artifact.id, payload, setRightRail],
  )

  const handleRefresh = useCallback(() => {
    queryClient.invalidateQueries({
      queryKey: artifactKeys.content(artifact.id, artifact.version_id),
    })
    queryClient.invalidateQueries({ queryKey: artifactKeys.conversation(artifact.conversation_id) })
  }, [artifact.conversation_id, artifact.id, artifact.version_id, queryClient])

  const handleFavorite = useCallback(() => {
    favoriteMutation.mutate({
      artifactId: artifact.id,
      isFavorite: !artifact.is_favorite,
    })
  }, [artifact.id, artifact.is_favorite, favoriteMutation])

  return (
    <header className="flex shrink-0 items-center gap-2 border-b border-border/60 px-3 py-2.5">
      <Button
        variant="ghost"
        size="icon-sm"
        className="xl:hidden"
        onClick={onClose}
        aria-label={t('closePanel')}
      >
        <XIcon className="size-4" />
      </Button>
      <div className="flex min-w-0 flex-1 items-center gap-2">
        <div className={cn('hidden shrink-0 items-center gap-1', canShowSource && 'xl:flex')}>
          <Button
            variant={previewMode === 'preview' ? 'secondary' : 'ghost'}
            size="icon-sm"
            aria-label={tArtifacts('previewMode')}
            onClick={() => setPreviewMode('preview')}
          >
            <EyeIcon className="size-4" />
          </Button>
          <Button
            variant={previewMode === 'code' ? 'secondary' : 'ghost'}
            size="icon-sm"
            aria-label={tArtifacts('codeMode')}
            disabled={!canShowSource}
            onClick={() => setPreviewMode('code')}
          >
            <CodeIcon className="size-4" />
          </Button>
        </div>
        <h2 className="truncate text-sm font-semibold text-foreground">{title}</h2>
        <span className="hidden shrink-0 text-xs text-muted-foreground xl:inline">
          · {artifact.extension?.toUpperCase() ?? tArtifacts(`kinds.${artifact.artifact_kind}`)}
        </span>
      </div>
      <div className="flex shrink-0 items-center gap-1">
        <Button
          variant="ghost"
          size="icon-sm"
          aria-label={tArtifacts('backToList')}
          onClick={() =>
            setRightRail({
              mode: 'artifacts',
              artifacts: {
                conversationId: payload.conversationId,
                selectedArtifactId: artifact.id,
                view: 'list',
              },
            })
          }
        >
          <ListIcon className="size-4" />
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          className="hidden xl:inline-flex"
          render={
            <a
              aria-label={tArtifacts('download')}
              href={resolveImageUrl(artifact.download_url) ?? artifact.download_url}
              download
            />
          }
        >
          <DownloadIcon className="size-4" />
        </Button>
        <DropdownMenu>
          <DropdownMenuTrigger
            render={<Button variant="ghost" size="icon-sm" aria-label={tArtifacts('openMenu')} />}
          >
            <MoreHorizontalIcon className="size-4" />
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="moldy-popover w-52">
            <DropdownMenuItem onClick={() => setPreviewMode('preview')}>
              {previewMode === 'preview' ? <CheckIcon /> : <EyeIcon />}
              {tArtifacts('previewMode')}
            </DropdownMenuItem>
            <DropdownMenuItem disabled={!canShowSource} onClick={() => setPreviewMode('code')}>
              {previewMode === 'code' ? <CheckIcon /> : <CodeIcon />}
              {tArtifacts('codeMode')}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem disabled={!canShowSource || copying} onClick={() => void copy()}>
              <CopyIcon />
              {copied ? tArtifacts('copied') : tArtifacts('copyContents')}
            </DropdownMenuItem>
            <DropdownMenuItem onClick={() => downloadArtifact(artifact)}>
              <DownloadIcon />
              {tArtifacts('downloadOriginal')}
            </DropdownMenuItem>
            <DropdownMenuItem onClick={handleFavorite}>
              <StarIcon className={cn(artifact.is_favorite && 'moldy-favorite-icon')} />
              {tArtifacts(artifact.is_favorite ? 'unfavorite' : 'favorite')}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
        <Button
          variant="ghost"
          size="icon-sm"
          className="hidden xl:inline-flex"
          aria-label={tArtifacts('refreshPreview')}
          onClick={handleRefresh}
        >
          <RefreshCcwIcon className="size-4" />
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          className="hidden xl:inline-flex"
          aria-label={tArtifacts(payload.wide ? 'restoreWidth' : 'widePreview')}
          title={tArtifacts(payload.wide ? 'restoreWidth' : 'widePreview')}
          onClick={() =>
            setRightRail({ mode: 'artifacts', artifacts: { ...payload, wide: !payload.wide } })
          }
        >
          {payload.wide ? (
            <Minimize2Icon className="size-4" />
          ) : (
            <Maximize2Icon className="size-4" />
          )}
        </Button>
        <Button
          variant="ghost"
          size="icon-sm"
          className="hidden xl:inline-flex"
          onClick={onClose}
          aria-label={t('closePanel')}
        >
          <XIcon className="size-4" />
        </Button>
      </div>
    </header>
  )
}
