import { useEffect, useId, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { useOfficeFrame } from '@/lib/hooks/use-office-frame'
import { Button } from '@/components/ui/button'
import type { ArtifactPreviewProvider, ArtifactPreviewProps } from '../preview-registry'
import styles from './docx-preview.module.css'
import { DocumentPreviewShell } from './document-preview-shell'
import { useArtifactArrayBuffer } from './use-artifact-binary'

export function DocxPreview(props: ArtifactPreviewProps) {
  if (process.env.NEXT_PUBLIC_MOLDY_WORD === 'true')
    return <WordBody key={props.artifact.version_id ?? props.artifact.id} {...props} />
  return <BuiltinDocx {...props} />
}

function WordBody(props: ArtifactPreviewProps) {
  const { artifact } = props
  const t = useTranslations('chat.rightRail.artifacts.documentPreview')
  const zoom = useTranslations('chat.documentRevision')
  const [fit, setFit] = useState(true)
  const binary = useArtifactArrayBuffer(artifact)
  const { frame, ready } = useOfficeFrame('word', binary.data, fit)
  if (ready === false) return <BuiltinDocx {...props} />
  return (
    <DocumentPreviewShell
      artifact={artifact}
      title={artifact.display_name}
      toolbar={
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-pressed={!fit}
          onClick={() => setFit(!fit)}
        >
          {fit ? zoom('actual') : zoom('fit')}
        </Button>
      }
      isLoading={binary.isLoading}
      error={binary.error ? t('errorTitle') : null}
    >
      <div role="status" className="px-3 py-2 text-xs text-muted-foreground">
        {ready ? t('wordBody') : t('loading')}
      </div>
      <iframe
        ref={frame}
        data-testid="word-body"
        title={artifact.display_name}
        className="block h-96 max-h-screen md:h-144 w-full border-0"
        sandbox="allow-scripts"
        referrerPolicy="no-referrer"
      />
    </DocumentPreviewShell>
  )
}

function BuiltinDocx({ artifact }: ArtifactPreviewProps) {
  const [original, setOriginal] = useState(false)
  const t = useTranslations('chat.documentRevision')
  const binary = useArtifactArrayBuffer(artifact)
  const ownClass = `moldy-docx-${useId()}`
  const bodyRef = useRef<HTMLDivElement | null>(null)
  const styleRef = useRef<HTMLDivElement | null>(null)
  const [renderError, setRenderError] = useState<string | null>(null)
  const [isRendering, setIsRendering] = useState(false)

  useEffect(() => {
    if (!binary.data || !bodyRef.current || !styleRef.current) return
    let cancelled = false
    const body = bodyRef.current
    const observer = new ResizeObserver(fitPage)
    function fitPage() {
      const pages = body.querySelectorAll<HTMLElement>('section.moldy-docx')
      const width = Math.max(0, ...Array.from(pages, (page) => page.offsetWidth))
      if (width && body.clientWidth) {
        const wrapper = body.querySelector<HTMLElement>('.moldy-docx-wrapper')
        const padding = wrapper ? parseFloat(getComputedStyle(wrapper).paddingInlineStart) : 0
        const scale = Math.min(1, Math.max(0.1, (body.clientWidth - padding * 2 - 2) / width))
        for (const page of pages) page.style.zoom = `var(--docx-page-scale, ${scale})`
      }
    }
    void (async () => {
      try {
        setIsRendering(true)
        setRenderError(null)
        const docx = await import('docx-preview')
        if (cancelled || !bodyRef.current || !styleRef.current) return
        bodyRef.current.replaceChildren()
        styleRef.current.replaceChildren()
        await docx.renderAsync(binary.data, bodyRef.current, styleRef.current, {
          className: ownClass,
          inWrapper: true,
          ignoreFonts: false,
          ignoreWidth: false,
          ignoreHeight: true,
          useBase64URL: true,
        })
        body.querySelector(`.${ownClass}-wrapper`)?.classList.add('moldy-docx-wrapper')
        for (const page of body.querySelectorAll(`section.${ownClass}`))
          page.classList.add('moldy-docx')
        if (!cancelled) {
          fitPage()
          observer.observe(body)
        }
      } catch (error) {
        if (!cancelled) setRenderError(error instanceof Error ? error.message : String(error))
      } finally {
        if (!cancelled) setIsRendering(false)
      }
    })()
    return () => {
      observer.disconnect()
      cancelled = true
    }
  }, [binary.data, ownClass])

  useEffect(() => {
    const body = bodyRef.current
    if (!body) return
    if (original) body.style.setProperty('--docx-page-scale', '1')
    else body.style.removeProperty('--docx-page-scale')
  }, [original, binary.data])
  const error = binary.error instanceof Error ? binary.error.message : renderError

  return (
    <DocumentPreviewShell
      artifact={artifact}
      title={artifact.display_name}
      toolbar={
        <Button
          type="button"
          variant="ghost"
          size="sm"
          aria-pressed={original}
          onClick={() => setOriginal(!original)}
        >
          {original ? t('fit') : t('actual')}
        </Button>
      }
      isLoading={binary.isLoading}
      error={error}
    >
      <div
        data-docx-viewport
        className={`${styles.viewport} max-h-[620px] overflow-auto bg-background p-2`}
      >
        {isRendering ? (
          <div className="px-4 py-8 text-center text-sm text-muted-foreground">
            {artifact.display_name}
          </div>
        ) : null}
        <div ref={styleRef} />
        <div ref={bodyRef} />
      </div>
    </DocumentPreviewShell>
  )
}

export const DocxPreviewProvider: ArtifactPreviewProvider = {
  id: 'docx',
  priority: 88,
  requiresText: false,
  extensions: ['docx'],
  mimeTypes: ['application/vnd.openxmlformats-officedocument.wordprocessingml.document'],
  render: (props) => <DocxPreview {...props} />,
}
