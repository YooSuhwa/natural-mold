import { readFileSync, writeFileSync, existsSync } from 'node:fs'
import { imageEvidence } from './image-evidence.mjs'
import { HwpDocument, initSync } from './rhwp/rhwp.js'
initSync({ module: readFileSync(new URL('./rhwp/rhwp_bg.wasm', import.meta.url)) })

function checkPrintArea(svg, runs) {
  const pictures = []
  for (const [tag] of svg.matchAll(/<image\b[^>]*>/g)) {
    const [x,y,w,h] = ['x','y','width','height'].map(key =>
      Number(tag.match(new RegExp(' ' + key + '="([0-9.]+)"'))?.[1]))
    if (!(x >= 8504/75 && y >= (5668+4252)/75 && w > 0 && h > 0 &&
          x+w <= (59528-8504)/75 && y+h <= (84186-4252-4252)/75)) {
      throw Error('Image outside print area')
    }
    for (const item of [...pictures, ...runs]) {
      if (item.text !== undefined && !item.text.trim()) continue
      if (![item.x, item.y, item.w, item.h].every(Number.isFinite)) {
        throw Error('Missing layout bounds')
      }
      if (x < item.x + item.w && item.x < x + w && y < item.y + item.h && item.y < y + h) {
        throw Error('Picture overlaps content')
      }
    }
    pictures.push({ x, y, w, h })
  }
  return pictures.length
}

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
      const { runs } = JSON.parse(doc.getPageTextLayout(i))
      const text=runs.map(r=>r.text).join('').replace(/\s/g,'')
      const images = existsSync('input.html') ? checkPrintArea(svg, runs) : imageEvidence(svg)
      content.push({text,images})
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
  const pages = inspect('result.hwpx')
  if (existsSync('input.html')) {
    const expected = readFileSync('input.html','utf8').match(/<img /g)?.length ?? 0
    if (pages.reduce((total,p)=>total+p.images,0) !== expected) throw Error('Lost image')
  }
}
