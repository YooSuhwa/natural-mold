import { useCallback, useEffect, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import type {
  PDFDocumentLoadingTask,
  PDFDocumentProxy,
  PDFPageProxy,
  RenderTask,
  TextLayer,
} from 'pdfjs-dist'
import { usePreviewPage } from '@/lib/hooks/use-preview-page'
import { usePdfPreview } from '@/lib/hooks/use-pdf-preview'
import { DocumentPreviewShell, PageButtons } from './document-preview-shell'
import type { ArtifactPreviewProvider, ArtifactPreviewProps } from '../preview-registry'
import styles from './pdf-page.module.css'

type PdfSource = ArrayBuffer | Blob

function PdfPage({
  document,
  pageIndex,
  name,
  onError,
}: {
  document: PDFDocumentProxy
  pageIndex: number
  name: string
  onError: () => void
}) {
  const t = useTranslations('chat.rightRail.artifacts')
  const canvas = useRef<HTMLCanvasElement>(null)
  const text = useRef<HTMLDivElement>(null)
  const [ready, setReady] = useState(false)
  useEffect(() => {
    const surface = canvas.current
    const container = text.current
    if (!surface || !container) return
    let cancelled = false
    let current: PDFPageProxy | undefined
    let render: RenderTask | undefined
    let layer: TextLayer | undefined
    let observer: ResizeObserver | undefined
    const draw = async () => {
      const [pdf, page] = await Promise.all([import('pdfjs-dist'), document.getPage(pageIndex + 1)])
      if (cancelled) return
      current = page
      const viewport = page.getViewport({ scale: 1 })
      const { width, height } = viewport
      if (!(width > 0 && height > 0 && Number.isFinite(width + height)))
        throw new Error('INVALID_PAGE')
      const scale = Math.min(2048 / width, 4096 / height, Math.sqrt(4194304 / (width * height)))
      surface.width = Math.ceil(width * scale)
      surface.height = Math.ceil(height * scale)
      render = page.render({ canvas: surface, viewport: page.getViewport({ scale }) })
      await render.promise
      if (cancelled) return
      observer = new ResizeObserver(([entry]) => {
        const scale = (entry.contentRect.width * viewport.userUnit) / width
        container.style.setProperty('--total-scale-factor', String(scale))
      })
      observer.observe(surface)
      setReady(true)
      layer = new pdf.TextLayer({
        container,
        viewport,
        textContentSource: page.streamTextContent(),
      })
      await layer.render()
    }
    void draw().catch(() => {
      if (!cancelled) onError()
    })
    return () => {
      cancelled = true
      render?.cancel()
      observer?.disconnect()
      layer?.cancel()
      current?.cleanup()
      container.replaceChildren()
      surface.width = 0
      surface.height = 0
    }
  }, [document, pageIndex, onError])
  return (
    <>
      {!ready && (
        <div role="status" className="px-4 py-8 text-center text-sm text-muted-foreground">
          {t('documentPreview.loading')}
        </div>
      )}
      <div data-slot="pdf-surface" className={ready ? 'relative' : 'invisible h-0 overflow-hidden'}>
        <canvas
          data-testid="pdf-page"
          ref={canvas}
          className="block h-auto w-full"
          role="img"
          aria-label={t('pdfPreviewTitle', { name })}
        />
        <div ref={text} data-testid="pdf-text" className={styles.textLayer} />
      </div>
    </>
  )
}

export function PdfReview({
  data,
  name,
  artifact,
}: {
  data: PdfSource
  name: string
  artifact?: ArtifactPreviewProps['artifact']
}) {
  const [loaded, setLoaded] = useState<{ source: PdfSource; document: PDFDocumentProxy }>()
  const [failed, setFailed] = useState<PdfSource>()
  const [pageIndex, setPageIndex, scoped] = usePreviewPage()
  useEffect(() => {
    let task: PDFDocumentLoadingTask | undefined
    let cancelled = false
    const open = async () => {
      const [pdf, bytes] = await Promise.all([
        import('pdfjs-dist'),
        data instanceof Blob ? data.arrayBuffer() : data.slice(0),
      ])
      if (cancelled) return
      const root = new URL('/vendor/pdfjs/' + pdf.version + '/', window.location.href).href
      pdf.GlobalWorkerOptions.workerSrc = root + 'pdf.worker.min.mjs'
      task = pdf.getDocument({
        data: new Uint8Array(bytes),
        cMapUrl: root + 'cmaps/',
        cMapPacked: true,
        standardFontDataUrl: root + 'standard_fonts/',
        wasmUrl: root + 'wasm/',
        iccUrl: root + 'iccs/',
        canvasMaxAreaInBytes: 33554432,
      })
      const document = await task.promise
      if (cancelled) return
      setPageIndex((current) => (scoped ? Math.min(current, document.numPages - 1) : 0))
      setLoaded({ source: data, document })
    }
    void open().catch(() => {
      if (!cancelled) setFailed(data)
    })
    return () => {
      cancelled = true
      void task?.destroy()
    }
  }, [data, scoped, setPageIndex])
  const document = loaded?.source === data ? loaded.document : undefined
  const onError = useCallback(() => setFailed(data), [data])
  return (
    <DocumentPreviewShell
      artifact={artifact}
      title={name}
      isLoading={!document && failed !== data}
      error={failed === data ? 'PDF_UNAVAILABLE' : null}
      fitPage
      toolbar={
        document && (
          <PageButtons
            pageIndex={pageIndex}
            pageCount={document.numPages}
            setPageIndex={setPageIndex}
          />
        )
      }
    >
      {document && (
        <div
          key={pageIndex}
          data-pdf-page={pageIndex + 1}
          className={
            artifact ? 'max-h-[620px] overflow-auto bg-paper' : 'max-h-96 overflow-auto bg-paper'
          }
        >
          <PdfPage document={document} pageIndex={pageIndex} name={name} onError={onError} />
        </div>
      )}
    </DocumentPreviewShell>
  )
}

function PdfPreview({ artifact }: ArtifactPreviewProps) {
  const pdf = usePdfPreview(artifact)
  if (pdf.data && !pdf.isFetching && !pdf.isError)
    return (
      <PdfReview
        key={artifact.id + '/' + (artifact.version_id ?? artifact.sha256)}
        artifact={artifact}
        data={pdf.data}
        name={artifact.display_name}
      />
    )
  return (
    <DocumentPreviewShell
      artifact={artifact}
      title={artifact.display_name}
      isLoading={pdf.isFetching}
      error="PDF_UNAVAILABLE"
    >
      {null}
    </DocumentPreviewShell>
  )
}

export const PdfPreviewProvider: ArtifactPreviewProvider = {
  id: 'pdf',
  priority: 90,
  requiresText: false,
  kinds: ['pdf'],
  extensions: ['pdf'],
  mimeTypes: ['application/pdf'],
  match: (artifact) => artifact.artifact_kind === 'pdf' || artifact.mime_type === 'application/pdf',
  render: (props) => <PdfPreview {...props} />,
}
