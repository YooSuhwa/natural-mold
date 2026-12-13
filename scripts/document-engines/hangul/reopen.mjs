import { readFileSync, writeFileSync, existsSync } from 'node:fs'
import { HwpDocument, initSync } from './rhwp/rhwp.js'
initSync({ module: readFileSync(new URL('./rhwp/rhwp_bg.wasm', import.meta.url)) })

function inspect(path, exportHwp=false) {
  const doc = new HwpDocument(readFileSync(path))
  try {
    doc.setDpi(96)
    const pages = doc.pageCount()
    if (pages < 1 || pages > 50) throw Error('page limit')
    const content = []
    for (let i = 0; i < pages; i++) {
      const svg=doc.renderPageSvg(i)
      if (!svg.includes('<svg')) throw Error('empty page')
      const text=JSON.parse(doc.getPageTextLayout(i)).runs.map(r=>r.text).join('').replace(/\s/g,'')
      content.push({text,images:svg.match(/<image\b/g)?.length??0})
    }
    if (exportHwp) writeFileSync('result.hwp',doc.exportHwp())
    return content
  } finally {
    doc.free()
  }
}

const reverse=existsSync('input.hwpx')
if (reverse || existsSync('input.hwp')) {
  const before=inspect(reverse?'input.hwpx':'input.hwp')
  if (reverse) inspect('layout.hwpx',true)
  const after=inspect(reverse?'result.hwp':'result.hwpx')
  if(!before.some(p=>p.text)||JSON.stringify(before)!==JSON.stringify(after)) throw Error('conversion changed content')
} else {
  inspect('result.hwpx')
}
