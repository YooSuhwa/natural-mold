import { readFileSync } from 'node:fs'
import { HwpDocument, initSync } from './rhwp/rhwp.js'
initSync({ module: readFileSync(new URL('./rhwp/rhwp_bg.wasm', import.meta.url)) })
const doc = new HwpDocument(readFileSync(0))
doc.setDpi(96)
try {
  const pages = []
  if (!doc.pageCount()) throw Error('Empty document')
  for (let i = 0; i < doc.pageCount(); i++) {
    const svg = doc.renderPageSvg(i)
    const {runs} = JSON.parse(doc.getPageTextLayout(i))
    const text = runs.map(r => r.text).join(' ').replace(/\s+/g, ' ').trim()
    const images = (svg.match(/<image\b/g) || []).length
    pages.push({page: i+1, characters: text.length, images, start: text.slice(0,34),
                end: text.slice(-22), check_sparse: text.length < 40 && !images})
  }
  process.stdout.write(JSON.stringify(pages))
} finally {
  doc.free()
}
