import { sha256 } from './document-session'
import chart from './chart-engine.json'
import slides from './slides-engine.json'
import word from './word-engine.json'

const paper =
  '<style>html,body{margin:0;background:white;color:#222;font:15px/1.45 Arial,sans-serif} main{box-sizing:border-box;padding:48px;width:780px;overflow-wrap:anywhere}table{border-collapse:collapse}td,th{padding:4px 7px}td p,th p{margin:0}img{max-width:100%;height:auto!important}p{white-space:pre-wrap}</style>'

const graph =
  '<style>body{margin:0;background:white;color:#222;text-align:center;font:14px/1.5 Arial,sans-serif}span{margin:0 6px}svg{display:block;width:100%;max-height:205px;margin:auto}.axis-label{font-size:medium;fill:#555}.data-label{font-size:large}</style>'

const engines = { slides, word, chart }
type Viewer = keyof typeof engines
const pending = new Map<Viewer, Promise<string>>()

export async function viewerFrame(viewer: Viewer, signal: AbortSignal) {
  signal.throwIfAborted()
  let request = pending.get(viewer)
  if (!request) {
    request = loadViewer(viewer).finally(() => pending.delete(viewer))
    pending.set(viewer, request)
  }
  try {
    return await request
  } finally {
    signal.throwIfAborted()
  }
}

async function loadViewer(viewer: Viewer) {
  const pin = engines[viewer]
  const response = await fetch('/document-engines/' + pin.build + '/' + viewer + '.js', {
    signal: AbortSignal.timeout(15000),
    redirect: 'error',
    credentials: 'same-origin',
  })
  if (!response.ok) throw Error('Viewer unavailable')
  const data = await response.arrayBuffer()
  if ((await sha256(data)) !== pin.script) throw Error('Viewer mismatch')
  const script = new TextDecoder().decode(data)
  if (/<\/script/i.test(script)) throw Error('Invalid bundle')
  return `<!doctype html><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'">${viewer === 'word' ? paper : viewer === 'chart' ? graph : ''}<body><main></main><script>${script}</script>`
}
