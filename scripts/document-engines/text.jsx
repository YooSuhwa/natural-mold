import { createRoot } from 'react-dom/client'
import { EditorView } from '@codemirror/view'
import { PlainTextEditor } from './PlainTextEditor'

function connect(event) {
  if (event.source !== parent || event.data?.type !== 'CONNECT' || event.data.protocol !== 1 ||
      event.ports.length !== 1 || typeof event.data.text !== 'string') return
  removeEventListener('message', connect)
  const { session_id, text, theme } = event.data
  const [port] = event.ports
  let seq = 0
  let current = text
  let dirty = false
  let previousSelection = ''
  const send = (type, payload, request_id = crypto.randomUUID()) =>
    port.postMessage({ protocol: 1, session_id, seq: ++seq, request_id, type, payload })
  function changed(value) {
    current = value
    if (dirty !== (current !== text)) {
      dirty = !dirty
      send('DIRTY', dirty)
    }
  }
  function selectionChanged() {
    const node = document.querySelector('.cm-content')
    const selection = node && EditorView.findFromDOM(node)?.state.selection.main
    if (!selection) return
    const { from, to } = selection
    const key = from + '-' + to
    if (key === previousSelection) return
    previousSelection = key
    send('SELECTION_CHANGED', from === to ? null : { kind: 'text', start: from, end: to })
  }
  const host = document.getElementById('root')
  for (const [key, value] of Object.entries(theme)) host.style.setProperty(key, value)
  const observer = new MutationObserver(() => {
    if (!host.querySelector('.cm-content')) return
    observer.disconnect()
    document.addEventListener('selectionchange', selectionChanged)
    document.addEventListener('keydown', (event) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') {
        event.preventDefault()
        if (dirty && !event.repeat) send('SAVE', null)
      }
    }, true)
    port.onmessage = ({ data }) => {
      if (data.protocol !== 1 || data.session_id !== session_id) return
      if (data.type === 'EXPORT') send('EXPORT_RESULT', current, data.request_id)
    }
    send('READY', null)
  })
  observer.observe(host, { subtree: true, childList: true })
  createRoot(host).render(<PlainTextEditor initialText={text} mode="plain" onChange={changed}
      className="source" spellcheck={false} />)
}
addEventListener('message', connect)
