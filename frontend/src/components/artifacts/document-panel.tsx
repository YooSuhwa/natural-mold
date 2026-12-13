'use client'

import { createContext, useContext, useEffect, useRef, useState, type ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { ConvertDocument } from './convert-document'
import { FieldEditor, FieldEditorHost } from './field-editor'
import { Input } from '@/components/ui/input'
import { Button } from '@/components/ui/button'
import { DialogShell } from '@/components/shared/dialog-shell'
import { useWorkingDocument } from '@/lib/hooks/use-working-document'
import { useFileProposal } from '@/lib/hooks/use-file-proposal'
import { artifactKeys } from '@/lib/api/artifacts'
import { editorFor, receiveEditorEvents, EDITOR_PROTOCOL } from '@/lib/api/document-editing'
import {
  closeSession,
  openDocument,
  uploadImages,
  validImages,
  type DocumentImage,
  type ImageChoice,
  type OpenDocument,
} from '@/lib/api/document-session'
import { useDocumentCapabilities } from '@/lib/chat/use-document-uploads'
import type { ArtifactSummary } from '@/lib/types'

type Props = {
  artifact: ArtifactSummary
  target?: string | null
  upload?: boolean
  onSaved?: (id: string, version: string, number: number) => void
  children: ReactNode
}

const EditorContext = createContext<((doc: OpenDocument) => void) | null>(null)

// Keep the active editor alive as the desktop rail switches to its mobile overlay.
export function DocumentEditorHost({ children }: { children: ReactNode }) {
  const [current, setCurrent] = useState<OpenDocument | null>(null)
  return (
    <EditorContext.Provider value={setCurrent}>
      <FieldEditorHost>{children}</FieldEditorHost>
      <ActiveEditor current={current} setCurrent={setCurrent} />
    </EditorContext.Provider>
  )
}

function ActiveEditor({
  current,
  setCurrent,
  onSaved,
}: {
  current: OpenDocument | null
  setCurrent: (doc: OpenDocument | null) => void
  onSaved?: Props['onSaved']
}) {
  useEffect(() => {
    if (!current) return
    return () => {
      void closeSession(current.artifact.id, current.session.session_id)
    }
  }, [current])
  return (
    <>
      {current && (
        <Editor
          current={current}
          close={() => setCurrent(null)}
          saved={(latest) => {
            setCurrent(null)
            onSaved?.(latest.id, latest.version_id, latest.version_number)
          }}
        />
      )}
    </>
  )
}

export function DocumentPanel(props: Props) {
  const { target, artifact } = props
  if (!target) return props.children
  return (
    <>
      <ConvertDocument
        key={[target, artifact.id, artifact.version_id].join('/')}
        artifact={artifact}
        target={target}
        upload={props.upload}
      />
      <EditPanel {...props} />
    </>
  )
}

function EditPanel(props: Props) {
  const { artifact, target, children } = props
  if (
    target &&
    ['hwpx', 'docx', 'pptx', 'xlsx', 'pdf'].includes(artifact.extension?.toLowerCase() ?? '')
  ) {
    return (
      <>
        <FieldEditor
          key={[artifact.id, artifact.version_id, target].join('/')}
          {...props}
          target={target}
        />
        {children}
      </>
    )
  }
  if (
    !target ||
    !artifact.extension ||
    !['md', 'markdown', 'html', 'htm'].includes(artifact.extension.toLowerCase())
  )
    return children
  return (
    <Panel key={[target, artifact.id, artifact.version_id].join('/')} {...props} target={target} />
  )
}

function Panel({ artifact, target, children, upload, onSaved }: Props & { target: string }) {
  const t = useTranslations('chat.documentRevision')
  const flags = editorFor(useDocumentCapabilities(true).data, artifact.extension ?? '')
  const cache = useQueryClient()
  const host = useContext(EditorContext)
  const [current, setCurrent] = useState<OpenDocument | null>(null)
  const [status, setStatus] = useState<'idle' | 'loading' | 'error'>('idle')
  const [images, setImages] = useState<ImageChoice[]>([])
  const [pick, setPick] = useState(false)
  const ready = validImages(images)
  const linked = useRef<DocumentImage[] | undefined>(undefined)
  const request = useRef<{
    intent: 'resume' | 'new' | null
    id: string
    controller: AbortController
  } | null>(null)
  function updateImages(items: ImageChoice[]) {
    request.current = null
    linked.current = undefined
    setStatus('idle')
    setImages(items)
  }
  async function open(intent: 'resume' | 'new' | null) {
    if (status === 'loading') return
    const previous = request.current
    previous?.controller.abort()
    const id = previous && previous.intent === intent ? previous.id : crypto.randomUUID()
    const controller = new AbortController()
    request.current = { id, controller, intent }
    setStatus('loading')
    try {
      if (images.length && intent === 'new') {
        linked.current ??= await uploadImages(images, controller.signal)
      }
      const result = await openDocument(
        artifact,
        target,
        intent,
        id,
        controller.signal,
        intent === 'new' ? linked.current : undefined,
      )
      if (!controller.signal.aborted && pick) {
        setPick(false)
        updateImages([])
      }
      if (controller.signal.aborted) return
      request.current = null
      if (host) host(result)
      else setCurrent(result)
      setStatus('idle')
      if (upload) void cache.invalidateQueries({ queryKey: artifactKeys.all })
    } catch {
      if (!controller.signal.aborted) setStatus('error')
    }
  }
  useEffect(() => () => request.current?.controller.abort(), [])
  if (
    !flags?.edit ||
    !flags.operations.includes('direct_edit') ||
    artifact.size_bytes > flags.max_bytes
  )
    return children
  return (
    <>
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={status === 'loading' || pick}
          onClick={() => void open(upload ? 'resume' : null)}
        >
          {status === 'loading' ? t('preparing') : upload ? t('editCopy') : t('editSource')}
        </Button>
        {upload && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={status === 'loading' || (pick && (!ready || !images.length))}
            onClick={() => void open('new')}
          >
            {pick ? t('newWithImages') : t('newCopy')}
          </Button>
        )}
        {upload && (
          <Button
            type="button"
            size="sm"
            variant="ghost"
            disabled={status === 'loading'}
            aria-expanded={pick}
            onClick={() => {
              updateImages([])
              setPick(!pick)
            }}
          >
            {pick ? t('cancel') : t('pickImages')}
          </Button>
        )}
        {upload && pick && (
          <fieldset disabled={status === 'loading'} className="grid min-w-0 w-full gap-2">
            <legend className="text-xs text-muted-foreground">{t('imageHelp')}</legend>
            <Input
              type="file"
              multiple
              accept="image/png,image/jpeg,image/gif,image/webp"
              aria-label={t('pickImages')}
              onChange={(e) =>
                updateImages(
                  Array.from(e.target.files ?? [], (file) => ({ file, path: file.name })),
                )
              }
            />
            {images.length <= 16 &&
              images.map(({ file, path }, i) => (
                <Input
                  key={i}
                  value={path}
                  aria-label={t('imagePath', { name: file.name })}
                  maxLength={256}
                  onChange={(e) =>
                    updateImages(
                      images.map((item, n) => (n === i ? { ...item, path: e.target.value } : item)),
                    )
                  }
                />
              ))}
            {!ready && (
              <p role="alert" className="text-sm text-destructive">
                {t('imageError')}
              </p>
            )}
          </fieldset>
        )}
        {status === 'error' && (
          <span role="alert" className="text-sm text-destructive">
            {t('openFailed')}
          </span>
        )}
      </div>
      {children}
      {!host && <ActiveEditor current={current} onSaved={onSaved} setCurrent={setCurrent} />}
    </>
  )
}

function Editor({
  current,
  close,
  saved,
}: {
  current: OpenDocument
  close: () => void
  saved: (latest: ArtifactSummary) => void
}) {
  const t = useTranslations('chat.documentRevision')
  const working = useWorkingDocument(current.target)
  const [selection, setSelection] = useState<{ start: number; end: number } | null>(null)
  const [dirty, setDirty] = useState(false)
  const [discard, setDiscard] = useState(false)
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading')
  const frame = useRef<HTMLIFrameElement>(null)
  const port = useRef<MessagePort | null>(null)
  const { review, receive, run, isPending, error } = useFileProposal(current, port, saved)
  useEffect(() => {
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = true
    }
    if (dirty) window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [dirty])
  useEffect(() => {
    const timer = setTimeout(() => setStatus((old) => (old === 'loading' ? 'error' : old)), 15000)
    return () => {
      clearTimeout(timer)
      port.current?.close()
    }
  }, [])
  function connect() {
    const element = frame.current
    if (!element?.contentWindow || port.current) return
    const channel = new MessageChannel()
    port.current = channel.port1
    const session_id = current.session.session_id
    const receiver = receiveEditorEvents(session_id, (event) => {
      receive(event)
      if (event.type === 'SELECTION_CHANGED') setSelection(event.payload)
      if (event.type === 'READY') setStatus('ready')
      if (event.type === 'DIRTY') setDirty(event.payload)
      if (event.type === 'ERROR') setStatus('error')
    })
    channel.port1.onmessage = ({ data }) => receiver.receive(data)
    const style = getComputedStyle(element)
    const theme = Object.fromEntries(
      Object.entries({
        surface: 'background',
        text: 'foreground',
        'text-muted': 'muted-foreground',
        border: 'border',
        'accent-soft': 'accent',
        hover: 'muted',
      }).map(([name, token]) => ['--' + name, style.getPropertyValue('--' + token)]),
    )
    // The opaque sandbox has no addressable origin. Only transfer to this verified frame.
    element.contentWindow.postMessage(
      { type: 'CONNECT', protocol: EDITOR_PROTOCOL, session_id, text: current.source.text, theme },
      '*',
      [channel.port2],
    )
  }
  return (
    <DialogShell
      open
      size="xl"
      height="tall"
      onOpenChange={(open) => {
        if (!open && !isPending) {
          if (review) {
            run('cancel')
            return
          }
          if (dirty) setDiscard(true)
          else close()
        }
      }}
    >
      <DialogShell.Header
        title={current.artifact.display_name}
        description={t('number', { number: current.artifact.version_number })}
      />
      <DialogShell.Body className="flex min-h-0 flex-col gap-2">
        <div className="flex flex-wrap items-center gap-2">
          {status === 'loading' && <span role="status">{t('preparing')}</span>}
          {status === 'error' && <span role="alert">{t('openFailed')}</span>}
          {error && (
            <span role="alert" className="text-sm text-destructive">
              {t(error)}
            </span>
          )}
          {!dirty && working.loaded && status === 'ready' && (
            <Button
              type="button"
              size="sm"
              variant="outline"
              disabled={working.action.isPending}
              onClick={() =>
                working.action.mutate(
                  {
                    id: current.artifact.id,
                    version_id: current.artifact.version_id,
                    selection: selection
                      ? { start: selection.start, end: selection.end }
                      : undefined,
                  },
                  { onSuccess: close },
                )
              }
            >
              {selection ? t('selectChat') : t('workHere')}
            </Button>
          )}
          {working.action.isError && <span role="alert">{t('conflict')}</span>}
          {review ? (
            <>
              <Button type="button" size="sm" disabled={isPending} onClick={() => run('confirm')}>
                {t('confirm')}
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={isPending}
                onClick={() => run('cancel')}
              >
                {t('cancel')}
              </Button>
            </>
          ) : (
            !discard && (
              <Button
                type="button"
                size="sm"
                disabled={isPending || !dirty || status !== 'ready'}
                onClick={() => run('review')}
              >
                {t('review')}
              </Button>
            )
          )}
          {!review && dirty && <span className="text-sm text-muted-foreground">{t('dirty')}</span>}
          {discard && (
            <>
              <Button type="button" variant="outline" size="sm" onClick={() => setDiscard(false)}>
                {t('keepEditing')}
              </Button>
              <Button type="button" variant="destructive" size="sm" onClick={close}>
                {t('discard')}
              </Button>
            </>
          )}
        </div>
        {review && (
          <div className="grid min-h-0 flex-1 gap-3 overflow-auto md:grid-cols-2">
            {(
              [
                ['originalText', current.source.text],
                ['editedText', review.text],
              ] as const
            ).map(([key, text]) => (
              <section key={key} className="flex min-h-0 flex-col gap-2">
                <h4 className="text-sm font-semibold">{t(key)}</h4>
                <pre className="min-h-0 flex-1 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted p-3 text-sm">
                  {text}
                </pre>
              </section>
            ))}
          </div>
        )}
        <iframe
          hidden={!!review}
          inert={isPending || !!review || discard}
          ref={frame}
          className="min-h-64 w-full flex-1 rounded-md border border-border"
          sandbox="allow-scripts"
          title={t('editSource')}
          srcDoc={current.frame}
          onLoad={connect}
        />
      </DialogShell.Body>
    </DialogShell>
  )
}
