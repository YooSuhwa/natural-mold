import { useEffect, useRef, useState } from 'react'
import { viewerFrame } from '@/lib/api/document-viewer'

export function useOfficeFrame(
  viewer: 'word' | 'chart',
  bytes: ArrayBuffer | undefined,
  fit = true,
) {
  const frame = useRef<HTMLIFrameElement | null>(null)
  const active = useRef<MessagePort | null>(null)
  const [state, setState] = useState<{ file: ArrayBuffer; ready: boolean }>()
  useEffect(() => {
    const target = frame.current
    if (!bytes || !target) return
    const abort = new AbortController()
    const { port1, port2 } = new MessageChannel()
    active.current = port1
    function release() {
      abort.abort()
      port1.close()
      port2.close()
      if (active.current === port1) active.current = null
      target?.removeAttribute('srcdoc')
    }
    const fail = () => {
      if (abort.signal.aborted) return
      clearTimeout(deadline)
      release()
      setState({ file: bytes, ready: false })
    }
    const deadline = setTimeout(fail, 20000)
    async function display() {
      if (!bytes || !target || !bytes.byteLength || bytes.byteLength > 4 * 1024 ** 2) return fail()
      const html = await viewerFrame(viewer, abort.signal)
      abort.signal.throwIfAborted()
      port1.onmessage = ({ data }) => {
        if (abort.signal.aborted) return
        if (data !== true) return fail()
        clearTimeout(deadline)
        setState({ file: bytes, ready: true })
      }
      target.addEventListener(
        'load',
        () => {
          const copy = bytes.slice(0)
          target.contentWindow?.postMessage(copy, '*', [copy, port2])
        },
        { once: true, signal: abort.signal },
      )
      target.srcdoc = html
    }
    void display().catch(fail)
    return () => {
      clearTimeout(deadline)
      release()
    }
  }, [bytes, viewer])
  const ready = state?.file === bytes ? state?.ready : undefined
  useEffect(() => {
    if (ready && viewer === 'word') active.current?.postMessage(fit)
  }, [fit, ready, viewer])
  return { frame, ready }
}
