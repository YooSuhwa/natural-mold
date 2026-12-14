import { readFileSync } from 'node:fs'
import { HwpDocument, initSync } from './rhwp/rhwp.js'

function overlaps(a,b){
  return Math.min(a.x+a.w,b.x+b.w)-Math.max(a.x,b.x)>3 &&
         Math.min(a.y+a.h,b.y+b.h)-Math.max(a.y,b.y)>Math.min(4,b.h*.45)
}

// rhwp can position two paragraphs in a cell on the same baseline.
// Compare the first glyph runs, not adjacent style runs of one paragraph.
function hasOverprintedParagraphs(runs) {
  const starts = new Map()
  for (const r of runs) {
    if (r.cellPath?.length !== 1 || r.cellParaIdx == null || r.charStart !== 0) continue
    const key = [r.secIdx,r.parentParaIdx,r.controlIdx,r.cellIdx,r.x,r.y].join(':')
    const previous = starts.get(key)
    if (previous && previous.cellParaIdx !== r.cellParaIdx && overlaps(previous,r)) return true
    starts.set(key,r)
  }
  return false
}

initSync({ module: readFileSync(new URL('./rhwp/rhwp_bg.wasm', import.meta.url)) })
const doc = new HwpDocument(readFileSync(0))
doc.setDpi(96)
try {
  const pages = []
  const tables = new Map()
  if (!doc.pageCount() || doc.pageCount()>500) throw Error('Unsupported page count')
  for (let i = 0; i < doc.pageCount(); i++) {
    const svg = doc.renderPageSvg(i)
    const {runs} = JSON.parse(doc.getPageTextLayout(i))
    const {controls} = JSON.parse(doc.getPageControlLayout(i))
    const shape = svg.match(/viewBox="0 0 ([\d.]+) ([\d.]+)"/)
    if(!shape || runs.length>15000 || controls.length>1500) throw Error('Unsupported layout')
    const width=Number(shape[1]),height=Number(shape[2])
    const body=runs.filter(r=>r.paraIdx!=null && r.paraIdx!==4294967295 && r.text.trim())
    const objects=controls.filter(c=>c.type==='image'||c.type==='table')
    const text = body.map(r => r.text).join('').replace(/\s+/g,' ').trim()
    const images = (svg.match(/<image\b/g) || []).length
    const issues=new Set()
    if(hasOverprintedParagraphs(body))issues.add('cell_text_overlap')
    const blocks=[...body,...objects]
    const bottom=Math.max(0,...blocks.map(r=>r.y+r.h))
    if(blocks.some(r=>r.x < -1 || r.y < -1 || r.x+r.w>width+2 || r.y+r.h>height+2))
      issues.add('page_overflow')
    // The rendered body can stop above the physical page edge. Only use a
    // single unambiguous clip. Several sections may have different margins.
    const clips = [...svg.matchAll(/<clipPath id="body-clip-\d+"><rect x="[\d.]+" y="([\d.]+)" width="[\d.]+" height="([\d.]+)"/g)]
    if (clips.length === 1) {
      const limit = Number(clips[0][1]) + Number(clips[0][2])
      if (blocks.some(r => r.y+r.h > limit+3)) issues.add('body_clip')
    }
    for(const box of objects){
      if(box.type==='image'){
        if(body.some(r=>overlaps(box,r)) || objects.some(t=>t.type==='table'&&overlaps(box,t)))
          issues.add('image_overlap')
        continue
      }
      const id=[box.secIdx,box.paraIdx,box.controlIdx].join('.')
      if(tables.has(id)&&tables.get(id)!==i){
        issues.add('split_table')
        const previous=pages[tables.get(id)].issues
        if(!previous.includes('split_table'))previous.push('split_table')
      }
      tables.set(id,i)
      if(body.some(r=>r.cellIdx==null && overlaps(box,r)))issues.add('table_overlap')
      if(body.some(r=>r.cellIdx==null && r.y<box.y && r.y+r.h>=box.y-1.5))issues.add('table_spacing')
      const cells=new Map((box.cells||[]).map(c=>[c.cellIdx,c]))
      for(const r of body){
        if(r.parentParaIdx!==box.paraIdx||r.controlIdx!==box.controlIdx||r.cellPath?.length!==1)continue
        const cell=cells.get(r.cellIdx)
        if(cell && (r.y+r.h>cell.y+cell.h+3 || r.x+r.w>cell.x+cell.w+3))issues.add('cell_overflow')
      }
    }
    if(/단위\s*[:：]\s*단위\s*[:：]/.test(text))issues.add('duplicate_unit')
    if(/[○◯]{2,}/.test(text))issues.add('placeholder')
    const fill=Math.round(100*bottom/height)
    const sparse=text.length<40&&!images||fill<55
    pages.push({page:i+1, characters:text.length,images,start:text.slice(0,34),
                end:text.slice(-22),check_sparse:sparse,content_end_percent:fill,issues:[...issues]})
  }
  process.stdout.write(JSON.stringify(pages))
} finally {
  doc.free()
}
