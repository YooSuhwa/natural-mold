export function overlaps(a,b){
  return Math.min(a.x+a.w,b.x+b.w)-Math.max(a.x,b.x)>3 &&
         Math.min(a.y+a.h,b.y+b.h)-Math.max(a.y,b.y)>Math.min(4,b.h*.45)
}

function inside(item,area,pad){
  return item.x>=area.x-pad && item.y>=area.y-pad &&
    item.x+item.w<=area.x+area.w+pad && item.y+item.h<=area.y+area.h+pad
}

function belongsTo(box,table){
  return box.cellIdx!=null && box.secIdx===table.secIdx &&
    box.paraIdx===table.paraIdx && box.outerTableControlIdx===table.controlIdx &&
    table.cells?.some(cell=>cell.cellIdx===box.cellIdx && inside(box,cell,1))
}

export function imageOverlaps(box,body,objects){
  let background
  for(const table of objects){
    if(table.type!=='table' || !overlaps(box,table) || belongsTo(box,table))continue
    const cell=box.paraIdx==null && box.secIdx==null && box.cellIdx==null &&
      table.cells?.find(c=>inside(c,box,.5)&&inside(box,c,.5))
    if(!cell || background)return true
    background={table,cell}
  }
  return body.some(r=>overlaps(box,r) && !(background &&
    r.secIdx===background.table.secIdx && r.parentParaIdx===background.table.paraIdx &&
    r.controlIdx===background.table.controlIdx && r.cellIdx===background.cell.cellIdx &&
    inside(r,background.cell,1)))
}

export function cellOverflow(r,cell,shapes,cells){
  if(r.y+r.h<=cell.y+cell.h+3 && r.x+r.w<=cell.x+cell.w+3)return false
  return !shapes.some(s=>{
    if(s.secIdx!==r.secIdx || s.paraIdx!==r.parentParaIdx ||
       s.outerTableControlIdx!==r.controlIdx || !inside(r,s,3))return false
    const owner=cells?.get(s.cellIdx) ?? (s.cellIdx===cell.cellIdx ? cell : null)
    return !owner || inside(r,owner,3)
  })
}

export function excerptText(runs) {
  return runs.map((r, i) => {
    const prev = runs[i - 1]
    if (!prev) return r.text
    const nextBlock = prev.paraIdx !== r.paraIdx || prev.cellIdx !== r.cellIdx ||
      prev.parentParaIdx !== r.parentParaIdx || prev.controlIdx !== r.controlIdx
    const nextLine = Math.abs(prev.y - r.y) > Math.min(prev.h, r.h) / 2
    return nextBlock || nextLine ? ' ' + r.text : r.text
  }).join('').replace(/\s+/g, ' ').trim()
}
