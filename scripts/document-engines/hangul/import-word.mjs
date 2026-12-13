import { readFileSync, writeFileSync } from 'node:fs'
import { HwpDocument, initSync } from './import/rhwp.js'

initSync({ module: readFileSync(new URL('./import/rhwp_bg.wasm', import.meta.url)) })
const doc = HwpDocument.createEmpty()
doc.createBlankDocument()
doc.pasteHtml(0, 0, 0, readFileSync('input.html', 'utf8'))
writeFileSync('result.hwpx', doc.exportHwpx())
doc.free()
