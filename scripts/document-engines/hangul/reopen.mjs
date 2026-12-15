import { readFileSync, writeFileSync, existsSync } from 'node:fs'
import { verifyPositions } from './verify-positions.mjs'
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
    if (existsSync('verify-positions.json')) {
      const source = new HwpDocument(readFileSync('source.hwpx'))
      try {
        source.setDpi(96)
        verifyPositions(source, doc, JSON.parse(readFileSync('verify-positions.json', 'utf8')))
      } finally {
        source.free()
      }
    }
    const content = []
    const tables = []
    const paragraphs = new Map()
    const report = existsSync('check-report')
    const edits = existsSync('report-edits.json') ? JSON.parse(readFileSync('report-edits.json', 'utf8')) : []
    const captions = edits.length > 0 && edits.every(e => e.role === 'caption')
    for (let i = 0; i < pages; i++) {
      const svg=doc.renderPageSvg(i)
      if (!svg.includes('<svg')) throw Error('empty page')
      const { runs } = JSON.parse(doc.getPageTextLayout(i))
      const text=runs.map(r=>r.text).join('').replace(/\s/g,'')
      const images = existsSync('input.html') ? checkPrintArea(svg, runs) : imageEvidence(svg)
      if (report || process.argv[2] === 'tables') {
        if (pages === 3 || captions || process.argv[2] === 'tables') {
          for (const run of runs) {
            if (run.cellIdx != null || run.secIdx !== 0 || !Number.isInteger(run.paraIdx) || run.paraIdx < 0 ||
                run.paraIdx > 2048 || !run.text) continue
            const key = run.paraIdx
            const value = paragraphs.get(key) ?? { paragraph: key, page: i + 1, text: '' }
            if (value.page !== i + 1 || value.text.length + run.text.length > 256 ||
                ![run.x, run.y, run.w, run.h].every(Number.isFinite) ||
                run.x < 0 || run.x + run.w > 794 || run.y < 0 || run.y + run.h > 1123) {
              value.page = 0
            }
            if (value.page) value.text += run.text.replace(/[\u00a0\u2007]/g, ' ')
            paragraphs.set(key, value)
          }
        }
        for (const node of JSON.parse(doc.getPageControlLayout(i)).controls) {
          if (node.type === 'table' && node.secIdx === 0) {
            tables.push({ page: i + 1, paragraph: node.paraIdx, rows: node.rowCount, columns: node.colCount })
          }
          if (report && node.type === 'image') {
            if (node.x < 0 || node.x + node.w > 794 || node.y < 0 || node.y + node.h > 1123 ||
                runs.some(r => r.text.trim() && node.x < r.x + r.w && r.x < node.x + node.w &&
                  node.y < r.y + r.h && r.y < node.y + node.h)) throw Error('Photo and text overlap')
          }
        }
      }
      content.push({text,images})
    }
    const isReport = pages === 3 && tables.length === 2 && tables[0].page === 2 &&
      tables[1].page === 3 && content.every((p,i) => p.text.startsWith('0' + (i+1) + '/'))
    const brief = pages === 10 && tables.some(t => t.page === 3 && t.columns === 6) &&
      tables.some(t => t.page === 9 && t.columns === 3) &&
      content.every((p,i) => p.text.startsWith(String(i+1).padStart(2,'0')+'/'))
    if (report && !captions && !isReport && !brief) throw Error('Unexpected page layout')
    if (report && existsSync('report-edits.json')) {
      for (const { paragraph, page, after } of edits) {
        const actual = paragraphs.get(paragraph)
        if (actual?.page !== page || actual.text !== after) throw Error('Paragraph not on requested page')
      }
    }
    if (process.argv[2] === 'tables') {
      if (isReport) tables[0].paragraphs = [...paragraphs.values()].filter(item => item.page)
      else if (tables.length) {
        const labels = [...paragraphs.values()].filter(item =>
          item.page && /^<표 [0-9]+> /.test(item.text) && item.text.length <= 120)
        if (labels.length && labels.length <= 100) tables[0].captions = labels
        const body = [...paragraphs.values()].filter(item =>
          item.page && item.text.trim() && !item.text.startsWith('<표 '))
        if (body.length && body.length <= 256) {
          tables[0].body = body
          tables[0].styled_body = true
        }
      }
      writeFileSync('tables.json', JSON.stringify(tables))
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
