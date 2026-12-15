'use client'
import { useEffect, useState, useRef } from 'react'
import { useQueryClient } from '@tanstack/react-query'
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

export type { OpenDocument }

export function useCloseSession(current: OpenDocument | null) {
  useEffect(() => {
    if (!current) return
    return () => {
      void closeSession(current.artifact.id, current.session.session_id)
    }
  }, [current])
}

export function useOpenDocument(
  artifact: ArtifactSummary,
  target: string,
  upload: boolean | undefined,
  host: ((doc: OpenDocument) => void) | null,
) {
  const flags = editorFor(useDocumentCapabilities(true).data, artifact.extension ?? '')
  const cache = useQueryClient()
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
  return { flags, current, setCurrent, status, images, pick, setPick, ready, open, updateImages }
}
export function useEditorBridge(current: OpenDocument, saved: (latest: ArtifactSummary) => void) {
  const working = useWorkingDocument(current.target)
  const [selection, setSelection] = useState<{ start: number; end: number } | null>(null)
  const [dirty, setDirty] = useState(false)
  const [discard, setDiscard] = useState(false)
  const [status, setStatus] = useState<'loading' | 'ready' | 'error'>('loading')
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
  function frame(element: HTMLIFrameElement | null) {
    if (!element) return
    const onLoad = () => connect(element)
    element.addEventListener('load', onLoad, { once: true })
    return () => element.removeEventListener('load', onLoad)
  }
  function connect(element: HTMLIFrameElement) {
    if (!element.contentWindow || port.current) return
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
    element.contentWindow.postMessage(
      { type: 'CONNECT', protocol: EDITOR_PROTOCOL, session_id, text: current.source.text, theme },
      '*',
      [channel.port2],
    )
  }
  return {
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
  }
}
