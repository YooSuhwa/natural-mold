/* eslint-disable @next/next/no-img-element */
import styles from './document-preview.module.css'
import { useTranslations } from 'next-intl'
import { useEffect, useState, useLayoutEffect, useRef } from 'react'
import { layoutHangulText } from './hangul-text-layer'
import { usePreviewPage } from '@/lib/hooks/use-preview-page'
import type { ArtifactPreviewProvider, ArtifactPreviewProps } from '../preview-registry'
import { DocumentPreviewShell, PageButtons } from './document-preview-shell'
import { useArtifactArrayBuffer } from './use-artifact-binary'

type RhwpModule = typeof import('@rhwp/core')

let rhwpInitPromise: Promise<RhwpModule> | null = null

function ensureMeasureTextWidth() {
  const target = globalThis as typeof globalThis & {
    measureTextWidth?: (font: string, text: string) => number
  }
  if (target.measureTextWidth) return
  const canvas = document.createElement('canvas')
  const context = canvas.getContext('2d')
  target.measureTextWidth = (font, text) => {
    if (!context) return text.length * 10
    context.font = font
    return context.measureText(text).width
  }
}

async function loadRhwp() {
  if (!rhwpInitPromise) {
    rhwpInitPromise = import('@rhwp/core').then(async (module) => {
      ensureMeasureTextWidth()
      await module.default({ module_or_path: '/vendor/rhwp/rhwp_bg.wasm' })
      return module
    })
  }
  return rhwpInitPromise
}

export function HwpPreview({ artifact }: ArtifactPreviewProps) {
  const binary = useArtifactArrayBuffer(artifact)
  return <HangulPages artifact={artifact} title={artifact.display_name} binary={binary} />
}

export function HangulPages({
  artifact,
  title,
  binary,
}: {
  artifact?: ArtifactPreviewProps['artifact']
  title: string
  binary: { data?: ArrayBuffer; isLoading?: boolean; error?: unknown }
}) {
  const t = useTranslations('chat.rightRail.artifacts.documentPreview')
  const [pageIndex, setPageIndex] = usePreviewPage()
  const [pageCount, setPageCount] = useState(0)
  const [renderError, setRenderError] = useState<string | null>(null)
  const instance = useRef<InstanceType<RhwpModule['HwpDocument']> | null>(null)
  const viewport = useRef<HTMLDivElement>(null)
  const [ready, setReady] = useState<ArrayBuffer | null>(null)
  const currentPage = useRef(pageIndex)
  useLayoutEffect(() => {
    currentPage.current = pageIndex
  }, [pageIndex])
  useLayoutEffect(() => {
    const view = viewport.current
    if (!view || !ready || typeof ResizeObserver === 'undefined') return
    let width = view.children[0]?.getBoundingClientRect().width
    const observer = new ResizeObserver(() => {
      const next = view.children[0]?.getBoundingClientRect().width
      const page = view.children[currentPage.current] as HTMLElement | undefined
      if (page && next && next !== width) {
        view.scrollTop = page.offsetTop
        width = next
      }
    })
    if (view.children[0]) observer.observe(view.children[0])
    return () => observer.disconnect()
  }, [ready])
  const first = useRef(true)
  const scrollToPage = (index: number) => {
    const view = viewport.current
    const page = view?.children[index]
    if (view && page)
      view.scrollTop +=
        ((page.getBoundingClientRect().top - view.getBoundingClientRect().top) * view.offsetWidth) /
        (view.getBoundingClientRect().width || 1)
    setPageIndex(index)
  }
  useEffect(() => {
    const bytes = binary.data
    if (!bytes) return
    let cancelled = false
    void loadRhwp()
      .then((rhwp) => {
        if (cancelled) return
        const doc = new rhwp.HwpDocument(new Uint8Array(bytes))
        instance.current = doc
        doc.setDpi(96)
        const total = doc.pageCount()
        if (total < 1 || total > 10000) throw new Error('Page count')
        if (currentPage.current >= total) first.current = true
        setPageCount(total)
        setPageIndex(Math.min(currentPage.current, total - 1))
        setRenderError(null)
        setReady(bytes)
      })
      .catch((error) => {
        if (!cancelled) setRenderError(String(error))
      })
    return () => {
      cancelled = true
      instance.current?.free()
      instance.current = null
    }
  }, [binary.data, setPageIndex])

  useLayoutEffect(() => {
    const doc = instance.current
    if (!doc || !ready) return
    const urls: Record<number, string> = {}
    try {
      for (let i = Math.max(0, pageIndex - 1); i < Math.min(pageCount, pageIndex + 2); i++) {
        const svg = doc.renderPageSvg(i)
        const layer =
          viewport.current?.children[i]?.querySelector<HTMLElement>('[data-hangul-text]')
        if (layer) layoutHangulText(layer, svg, () => doc.getPageTextLayout(i))
        urls[i] = URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml' }))
      }
      for (const [index, url] of Object.entries(urls)) {
        const img = viewport.current?.children[Number(index)]?.querySelector('img')
        if (img) img.src = url
      }
      if (first.current) {
        first.current = false
        const view = viewport.current
        const page = view?.children[pageIndex]
        if (view && page) view.scrollTop = (page as HTMLElement).offsetTop
      }
    } catch (error) {
      queueMicrotask(() => {
        if (doc === instance.current) setRenderError(String(error))
      })
    }
    return () => Object.values(urls).forEach((url) => URL.revokeObjectURL(url))
  }, [ready, pageIndex, pageCount])
  const error = binary.error ? String(binary.error) : renderError
  return (
    <DocumentPreviewShell
      artifact={artifact}
      title={title}
      isLoading={!ready && binary.isLoading}
      refreshing={!!ready && ready !== binary.data}
      error={error}
      fitPage
      toolbar={
        pageCount > 0 && (
          <PageButtons pageIndex={pageIndex} pageCount={pageCount} setPageIndex={scrollToPage} />
        )
      }
    >
      <div
        ref={viewport}
        className={`${styles.viewport} relative overflow-y-auto overscroll-contain bg-background px-3`}
        onScroll={(event) => {
          const view = event.currentTarget
          const pages = view.children
          const height = (pages[0] as HTMLElement | undefined)?.offsetHeight || view.clientHeight
          const middle = view.scrollTop + Math.min(height, view.clientHeight) / 2
          let low = 0,
            high = pages.length - 1
          while (low < high) {
            const mid = Math.ceil((low + high) / 2)
            if ((pages[mid] as HTMLElement).offsetTop <= middle) low = mid
            else high = mid - 1
          }
          if (view.clientHeight && pages.length && view.scrollHeight > view.clientHeight) {
            setPageIndex(
              view.scrollTop + view.clientHeight >= view.scrollHeight - 1 ? pages.length - 1 : low,
            )
          }
        }}
      >
        {ready ? (
          Array.from({ length: pageCount }, (_, i) => (
            <div
              key={i}
              data-hangul-page={i + 1}
              className={`${styles.page} relative mb-3 w-full border border-border bg-paper`}
            >
              {Math.abs(i - pageIndex) <= 1 && (
                <>
                  <img
                    draggable={false}
                    alt={i === pageIndex ? title : t('page', { current: i + 1, total: pageCount })}
                    className="size-full object-contain select-none"
                  />
                  {artifact?.version_id && (
                    <div aria-hidden="true" data-hangul-text="" className={styles.selectable} />
                  )}
                </>
              )}
            </div>
          ))
        ) : (
          <div className="px-4 py-8 text-center text-sm text-muted-foreground">{t('loading')}</div>
        )}
      </div>
    </DocumentPreviewShell>
  )
}

export const HwpPreviewProvider: ArtifactPreviewProvider = {
  id: 'hwp-hwpx',
  priority: 89,
  requiresText: false,
  extensions: ['hwp', 'hwpx'],
  mimeTypes: ['application/x-hwp', 'application/x-hwpx', 'application/hwp+zip'],
  render: (props) => <HwpPreview {...props} />,
}
