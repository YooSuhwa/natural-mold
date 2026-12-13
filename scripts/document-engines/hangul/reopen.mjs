import { readFileSync } from 'node:fs'
import { HwpDocument, initSync } from './rhwp/rhwp.js'

initSync({ module: readFileSync(new URL('./rhwp/rhwp_bg.wasm', import.meta.url)) })
const document = new HwpDocument(new Uint8Array(readFileSync('result.hwpx')))
try {
  document.setDpi(96)
  const pages = document.pageCount()
  if (pages < 1 || pages > 50) throw Error('page limit')
  for (let i = 0; i < pages; i++) {
    if (!document.renderPageSvg(i).includes('<svg')) throw Error('empty page')
  }
} finally {
  document.free()
}
