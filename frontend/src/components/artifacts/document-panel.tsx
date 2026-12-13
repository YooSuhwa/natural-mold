'use client'

import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { DialogShell } from '@/components/shared/dialog-shell'
import { artifactKeys } from '@/lib/api/artifacts'
import { editorFor, receiveEditorEvents, EDITOR_PROTOCOL } from '@/lib/api/document-editing'
import { closeSession, openDocument, type OpenDocument } from '@/lib/api/document-session'
import { useDocumentCapabilities } from '@/lib/chat/use-document-uploads'
import type { ArtifactSummary } from '@/lib/types'

type Props = {
  artifact: ArtifactSummary
  target?: string | null
  upload?: boolean
  onSaved?: (id: string, version: string, number: number) => void
  children: ReactNode
}

export function DocumentPanel(props: Props) {
  const { artifact, target, children } = props
  if (
    !target ||
    !artifact.extension ||
    !['md', 'markdown'].includes(artifact.extension.toLowerCase())
  )
    return children
  return (
    <Panel key={[target, artifact.id, artifact.version_id].join('/')} {...props} target={target} />
  )
}

function Panel({ artifact, target, children, upload }: Props & { target: string }) {
  const t = useTranslations('chat.documentRevision')
  const flags = editorFor(useDocumentCapabilities(true).data, artifact.extension ?? '')
  const cache = useQueryClient()
  const [current, setCurrent] = useState<OpenDocument | null>(null)
  const [status, setStatus] = useState<'idle' | 'loading' | 'error'>('idle')
  const request = useRef<{
    intent: 'resume' | 'new' | null
    id: string
    controller: AbortController
  } | null>(null)
  useEffect(() => () => request.current?.controller.abort(), [])
  useEffect(() => {
    if (!current) return
    return () => {
      void closeSession(current.artifact.id, current.session.session_id)
    }
  }, [current])
  async function open(intent: 'resume' | 'new' | null) {
    if (status === 'loading') return
    const previous = request.current
    previous?.controller.abort()
    const id = previous && previous.intent === intent ? previous.id : crypto.randomUUID()
    const controller = new AbortController()
    request.current = { id, controller, intent }
    setStatus('loading')
    try {
      const result = await openDocument(artifact, target, intent, id, controller.signal)
      if (controller.signal.aborted) return
      request.current = null
      setCurrent(result)
      setStatus('idle')
      if (upload) void cache.invalidateQueries({ queryKey: artifactKeys.all })
    } catch {
      if (!controller.signal.aborted) setStatus('error')
    }
  }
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
          disabled={status === 'loading'}
          onClick={() => void open(upload ? 'resume' : null)}
        >
          {status === 'loading' ? t('preparing') : upload ? t('editCopy') : t('editSource')}
        </Button>
        {upload && (
          <Button
            type="button"
            variant="ghost"
            size="sm"
            disabled={status === 'loading'}
            onClick={() => void open('new')}
          >
            {t('newCopy')}
          </Button>
        )}
        {status === 'error' && (
          <span role="alert" className="text-sm text-destructive">
            {t('openFailed')}
          </span>
        )}
      </div>
      {children}
      {current && <Editor current={current} close={() => setCurrent(null)} />}
    </>
  )
}

function Editor({ current, close }: { current: OpenDocument; close: () => void }) {
  const t = useTranslations('chat.documentRevision')
  const [dirty, setDirty] = useState(false)
  const [discard, setDiscard] = useState(false)
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading')
  const frame = useRef<HTMLIFrameElement>(null)
  const port = useRef<MessagePort | null>(null)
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
        if (!open) {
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
          {dirty && <span className="text-sm text-muted-foreground">{t('dirty')}</span>}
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
        <iframe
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
