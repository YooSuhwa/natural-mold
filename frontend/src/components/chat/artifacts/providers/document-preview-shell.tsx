import {
  ChevronLeftIcon,
  ChevronRightIcon,
  DownloadIcon,
  ScanIcon,
  ZoomInIcon,
  ZoomOutIcon,
} from 'lucide-react'
import { useTranslations } from 'next-intl'
import { useSideChat } from '../../side-chat/side-chat-context'
import { useScopedPreview, usePreviewZoom, usePreviewScroll } from '@/lib/hooks/use-preview-page'
import { type ReactNode } from 'react'
import styles from './document-preview.module.css'
import { Button } from '@/components/ui/button'
import { resolveImageUrl } from '@/lib/utils'
import type { ArtifactSummary } from '@/lib/types'

const zoomClasses: Record<number, string> = {
  0: 'w-full',
  75: '[zoom:0.75] w-3/4',
  100: '[zoom:1] w-full',
  125: '[zoom:1.25] w-5/4',
  150: '[zoom:1.5] w-3/2',
}

interface DocumentPreviewShellProps {
  artifact?: ArtifactSummary
  title: string
  isLoading?: boolean
  refreshing?: boolean
  error?: string | null
  toolbar?: ReactNode
  fitPage?: boolean
  children: ReactNode
}

export function DocumentPreviewShell(props: DocumentPreviewShellProps) {
  const { artifact } = props
  const scoped = useScopedPreview()
  const key = !artifact
    ? props.title
    : scoped
      ? artifact.id
      : artifact.id + '/' + (artifact.version_id ?? artifact.sha256)
  return <DocumentBody key={key} {...props} />
}

function AnnotationHost() {
  const workspace = useSideChat()
  const register = workspace?.registerAnnotationHost
  if (!register) return null
  return <div ref={register} data-slot="document-annotations" className={styles.annotations} />
}

function DocumentBody({
  artifact,
  title,
  isLoading = false,
  refreshing,
  error = null,
  toolbar,
  fitPage,
  children,
}: DocumentPreviewShellProps) {
  const previewScroll = usePreviewScroll()
  const [scale, setZoom] = usePreviewZoom()
  const zoom = !fitPage && scale === 0 ? 100 : scale
  const t = useTranslations('chat.rightRail.artifacts.documentPreview')
  const downloadUrl = artifact
    ? (resolveImageUrl(artifact.download_url) ?? artifact.download_url)
    : null

  if (isLoading) {
    return (
      <div
        role="status"
        className="moldy-muted-panel px-4 py-8 text-center text-sm text-muted-foreground"
      >
        {t('loading')}
      </div>
    )
  }

  if (error) {
    return (
      <div
        role="alert"
        className="moldy-muted-panel flex flex-col items-center gap-3 px-4 py-8 text-center"
      >
        <div>
          <p className="text-sm font-medium text-foreground">{t('errorTitle')}</p>
        </div>
        {downloadUrl && (
          <Button size="sm" render={<a aria-label={t('downloadInstead')} href={downloadUrl} />}>
            <DownloadIcon className="size-4" />
            {t('downloadInstead')}
          </Button>
        )}
      </div>
    )
  }

  return (
    <div aria-busy={refreshing} className="relative overflow-hidden border border-border bg-card">
      <div className="flex min-h-10 flex-wrap items-center justify-between gap-2 border-b border-border/60 px-3 py-2 text-xs">
        <span className="min-w-0 flex-1 basis-24 truncate font-medium text-foreground">
          {refreshing ? <span role="status">{t('loading')}</span> : title}
        </span>
        <div className="flex items-center gap-1">
          {fitPage && (
            <Button
              type="button"
              variant={zoom === 0 ? 'secondary' : 'ghost'}
              size="icon-xs"
              aria-pressed={zoom === 0}
              aria-label={t('fitPage')}
              title={t('fitPage')}
              onClick={() => setZoom(zoom === 0 ? 100 : 0)}
            >
              <ScanIcon className="size-3.5" />
            </Button>
          )}
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            disabled={zoom <= 75}
            aria-label={t('zoomOut')}
            onClick={() => setZoom(Math.max(75, zoom - 25))}
          >
            <ZoomOutIcon className="size-3.5" />
          </Button>
          <output className="w-10 text-center tabular-nums">
            {zoom === 0 ? t('fitted') : `${zoom}%`}
          </output>
          <Button
            type="button"
            variant="ghost"
            size="icon-xs"
            disabled={zoom >= 150}
            aria-label={t('zoomIn')}
            onClick={() => setZoom(zoom === 0 ? 75 : Math.min(150, zoom + 25))}
          >
            <ZoomInIcon className="size-3.5" />
          </Button>
        </div>
        {toolbar ? <div className="flex shrink-0 items-center gap-1">{toolbar}</div> : null}
      </div>
      <div className="relative">
        <div className="overflow-auto">
          <div
            ref={previewScroll}
            data-slot="document-body"
            data-zoom={zoom}
            inert={refreshing}
            className={`${styles.body} mx-auto ${zoomClasses[zoom]}`}
          >
            {children}
          </div>
        </div>
        {artifact?.version_id && <AnnotationHost />}
      </div>
    </div>
  )
}

export function PageButtons({
  pageIndex,
  pageCount,
  setPageIndex,
}: {
  pageIndex: number
  pageCount: number
  setPageIndex: (index: number) => void
}) {
  const t = useTranslations('chat.rightRail.artifacts.documentPreview')
  return (
    <>
      <Button
        variant="ghost"
        size="icon-xs"
        onClick={() => setPageIndex(pageIndex - 1)}
        disabled={pageIndex <= 0}
        aria-label={t('previousPage')}
      >
        <ChevronLeftIcon className="size-3.5" />
      </Button>
      <span className="min-w-16 text-center text-xs text-muted-foreground">
        {t('page', { current: pageIndex + 1, total: pageCount })}
      </span>
      <Button
        variant="ghost"
        size="icon-xs"
        onClick={() => setPageIndex(pageIndex + 1)}
        disabled={pageIndex >= pageCount - 1}
        aria-label={t('nextPage')}
      >
        <ChevronRightIcon className="size-3.5" />
      </Button>
    </>
  )
}
