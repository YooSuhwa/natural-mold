'use client'

import { createContext, useContext, useState, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { ConvertDocument } from './convert-document'
import { FieldEditor, FieldEditorHost } from './field-editor'
import { Input } from '@/components/ui/input'
import { Button } from '@/components/ui/button'
import { DialogShell } from '@/components/shared/dialog-shell'
import {
  useCloseSession,
  useEditorBridge,
  useOpenDocument,
  type OpenDocument,
} from '@/lib/hooks/use-document-editor'
import type { ArtifactSummary } from '@/lib/types'
import { PreviewPageHost, PreviewPageScope } from '@/lib/hooks/use-preview-page'

type Props = {
  artifact: ArtifactSummary
  target?: string | null
  upload?: boolean
  onSaved?: (id: string, version: string, number: number) => void
  children: ReactNode
}

const EditorContext = createContext<((doc: OpenDocument) => void) | null>(null)

export function DocumentEditorHost({ children }: { children: ReactNode }) {
  const [current, setCurrent] = useState<OpenDocument | null>(null)
  return (
    <EditorContext.Provider value={setCurrent}>
      <PreviewPageHost>
        <FieldEditorHost>{children}</FieldEditorHost>
      </PreviewPageHost>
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
  useCloseSession(current)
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
  const t = useTranslations('chat.documentRevision')
  if (!target) return props.children
  const documentKey = JSON.stringify([target, artifact.id, !!props.upload])
  return (
    <>
      <details className="group text-xs text-muted-foreground has-[>summary:only-child]:hidden">
        <summary className="cursor-pointer py-1">{t('moreTools')}</summary>
        <ConvertDocument
          key={[target, artifact.id, artifact.version_id].join('/')}
          artifact={artifact}
          target={target}
          upload={props.upload}
        />
        {['hwpx', 'docx', 'pptx', 'xlsx', 'pdf'].includes(
          artifact.extension?.toLowerCase() ?? '',
        ) && (
          <FieldEditor
            key={[artifact.id, artifact.version_id, target].join('/')}
            {...props}
            target={target}
          />
        )}
      </details>
      <PreviewPageScope key={documentKey} documentKey={documentKey}>
        <EditPanel {...props} />
      </PreviewPageScope>
    </>
  )
}

function EditPanel(props: Props) {
  const { artifact, target, children } = props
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
  const host = useContext(EditorContext)
  const { flags, current, setCurrent, status, images, pick, setPick, ready, open, updateImages } =
    useOpenDocument(artifact, target, upload, host)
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
  const {
    working,
    selection,
    dirty,
    discard,
    setDiscard,
    status,
    frame,
    review,
    run,
    isPending,
    error,
  } = useEditorBridge(current, saved)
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
        />
      </DialogShell.Body>
    </DialogShell>
  )
}
