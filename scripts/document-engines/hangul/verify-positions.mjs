function pageLayout(doc,page){
  const {width,height}=JSON.parse(doc.getPageInfo(page))
  const {runs}=JSON.parse(doc.getPageTextLayout(page))
  const {controls}=JSON.parse(doc.getPageControlLayout(page))
  if(!(width>0 && height>0) || runs.length>15000 || controls.length>1500)throw Error('Invalid page')
  return {runs,controls,bounds:{x:0,y:0,w:width,h:height}}
}

function inside(r,box){
  return r.w>=0 && r.h>0 && r.x>=box.x-1 && r.y>=box.y-1 &&
    r.x+r.w<=box.x+box.w+1 && r.y+r.h<=box.y+box.h+1
}

function overlaps(a,b){
  return Math.min(a.x+a.w,b.x+b.w)-Math.max(a.x,b.x)>1 &&
    Math.min(a.y+a.h,b.y+b.h)-Math.max(a.y,b.y)>2
}

function lines({runs,controls,bounds},edit,expected,checked){
  const isCell=edit.cell!=null
  let container
  if(isCell){
    const matches=controls.filter(c=>c.type==='table' && c.secIdx===0 && c.paraIdx===edit.paragraph)
    if(matches.length!==1)throw Error('Table not unique')
    container=matches[0]
    bounds=container.cells?.find(c=>c.cellIdx===edit.cell)
    if(!bounds)throw Error('Cell not found')
  }
  const selected=runs.filter(r=>r.secIdx===0 && (isCell ?
    r.parentParaIdx===edit.paragraph && r.controlIdx===container.controlIdx &&
      r.cellIdx===edit.cell && r.cellParaIdx===edit.part && r.cellPath?.length===1 :
    r.paraIdx===edit.paragraph && r.cellIdx==null))
  const text=selected.map(r=>r.text).join('').replace(/[\u00a0\u2007]/g,' ')
  if(!selected.length || text!==expected)throw Error('Unexpected selected text')
  if(checked){
    const chosen=new Set(selected)
    const neighbours=runs.filter(r=>!chosen.has(r) && r.text.trim())
    const obstacles=controls.filter(c=>c!==container && (c.type==='image'||c.type==='table'))
    for(const r of selected){
      if(!inside(r,bounds) || neighbours.some(o=>overlaps(r,o)) || obstacles.some(o=>overlaps(r,o))){
        throw Error('Selected text does not fit')
      }
    }
  }
  return selected
}

export function verifyPositions(source,result,edits){
  if(!edits.length || edits.length>20 || source.pageCount()!==result.pageCount())throw Error('Page count changed')
  for(const number of new Set(edits.map(e=>e.page))){
    if(!Number.isInteger(number)||number<1||number>result.pageCount())throw Error('Missing edit page')
    const before=pageLayout(source,number-1)
    const after=pageLayout(result,number-1)
    const boxes=page=>page.controls.filter(c=>['table','image'].includes(c.type))
      .map(c=>[c.type,c.paraIdx,c.x,c.y,c.w,c.h])
    if(JSON.stringify(boxes(before))!==JSON.stringify(boxes(after)))throw Error('Object moved')
    for(const edit of edits.filter(e=>e.page===number)){
      const old=lines(before,edit,edit.before,false)
      const next=lines(after,edit,edit.after,true)
      if(new Set(next.map(r=>r.y)).size>new Set(old.map(r=>r.y)).size)throw Error('Extra line')
    }
  }
}

