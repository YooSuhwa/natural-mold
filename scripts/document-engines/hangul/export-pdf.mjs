import { readFileSync, writeFileSync } from 'node:fs'
import { HwpDocument, initSync } from './rhwp/rhwp.js'

initSync({ module: readFileSync(new URL('./rhwp/rhwp_bg.wasm', import.meta.url)) })
const doc = new HwpDocument(readFileSync('source.hwpx'))
doc.setDpi(96)
const count = doc.pageCount()
if (count < 1 || count > 12) throw Error('Page limit')
let length = 0
for (let i = 0; i < count; i++) {
  const svg = doc.renderPageSvg(i)
  const layout = doc.getPageTextLayout(i)
  length += Buffer.byteLength(svg) + Buffer.byteLength(layout)
  if (length > 24 * 1024 ** 2) throw Error('Oversize rendering')
  writeFileSync(i + '.svg', svg)
  writeFileSync(i + '.json', layout)
}
doc.free()
