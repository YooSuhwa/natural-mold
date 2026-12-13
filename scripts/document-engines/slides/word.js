import { Editor } from '@tiptap/core'
import JSZip from 'jszip'
import { parseDocx } from '../packages/docx-engine/src/index.ts'
import { assertZipInflatesWithinLimits } from '../packages/zip-gate/src/index.ts'
import { blocksToPmDoc, pmDocOptions } from '../apps/docs/src/renderer/editor/convert.ts'
import { editorExtensions } from '../apps/docs/src/renderer/editor/extensions.ts'

const normalize = (text) => text.replace(/[\s\u2060\u200b\u00ad\uFEFF]/g, '')
async function read(bytes) {
  if (!(bytes instanceof ArrayBuffer) || !bytes.byteLength || bytes.byteLength > 4 * 1024 ** 2)
    throw Error()
  const raw = new Uint8Array(bytes)
  await assertZipInflatesWithinLimits(raw, {
    maxParts: 1024,
    maxPartBytes: 4 * 1024 ** 2,
    maxTotalBytes: 24 * 1024 ** 2,
  })
  const zip = await JSZip.loadAsync(raw)
  const part = zip.file('word/document.xml')
  if (
    !part ||
    Object.keys(zip.files).some((key) =>
      /vbaProject|^word\/(embeddings|activeX|charts)\//i.test(key),
    )
  )
    throw Error()
  const xml = await part.async('string')
  if (/<!DOCTYPE|<!ENTITY/i.test(xml)) throw Error()
  const source = new DOMParser().parseFromString(xml, 'application/xml')
  const items = (name) => Array.from(source.getElementsByTagNameNS('*', name))
  if (
    items('parsererror').length ||
    items('altChunk').length ||
    items('p').length > 2000 ||
    items('tbl').length > 60 ||
    items('drawing').length > 16
  )
    throw Error()
  const expected = normalize(
    items('t')
      .map((n) => n.textContent)
      .join(''),
  )
  if (!expected || expected.length > 150000) throw Error()
  const parsed = await parseDocx(raw)
  const content = blocksToPmDoc(parsed.blocks, parsed.sections, pmDocOptions(parsed))
  const editor = new Editor({
    element: document.createElement('div'),
    editable: false,
    extensions: editorExtensions,
    content,
  })
  try {
    const page = editor.view.dom.cloneNode(true)
    for (const node of page.querySelectorAll(
      'button,input,textarea,select,.doc-move-handle,.img-resize-handle,.doc-table-handle,.doc-table-resize,[data-resize-handle],script,style,object,iframe,embed,video,audio,link,meta,form',
    ))
      node.remove()
    for (const node of [page, ...page.querySelectorAll('*')]) {
      for (const name of node.getAttributeNames()) {
        if (
          /^(on|title$|tabindex$|draggable$|contenteditable$|target$|href$|xlink:href$|autofocus$)/i.test(
            name,
          )
        )
          node.removeAttribute(name)
      }
    }
    if (
      normalize(page.textContent) !== expected ||
      page.querySelectorAll('table').length !== items('tbl').length
    )
      throw Error()
    const pictures = page.querySelectorAll('img')
    if (pictures.length !== items('drawing').length) throw Error()
    let pixels = 0
    for (const image of pictures) {
      if (!/^data:image\/(png|jpeg);base64,/i.test(image.src)) throw Error()
      await image.decode()
      pixels += image.naturalWidth * image.naturalHeight
      if (pixels > 12000000) throw Error()
    }
    return page
  } finally {
    editor.destroy()
  }
}
window.addEventListener('message', async function receive(event) {
  if (event.source !== parent || event.ports.length !== 1) return
  window.removeEventListener('message', receive)
  const port = event.ports[0]
  try {
    const page = await read(event.data)
    const main = document.querySelector('main')
    main.append(page)
    let fit = true
    function resize() {
      const scale = fit
        ? Math.min(1, document.documentElement.clientWidth / Math.max(780, main.scrollWidth))
        : 1
      main.style.zoom = String(scale)
    }
    resize()
    window.addEventListener('resize', resize)
    port.onmessage = ({ data }) => {
      fit = data !== false
      resize()
    }
    port.postMessage(true)
  } catch {
    port.postMessage(false)
  }
})
