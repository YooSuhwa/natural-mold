import assert from 'node:assert/strict'
import test from 'node:test'
import { verifyPositions } from './verify-positions.mjs'

const table={type:'table',secIdx:0,paraIdx:8,controlIdx:0,x:10,y:20,w:180,h:70,cells:[
  {cellIdx:1,x:10,y:20,w:150,h:70},
]}
const cell={secIdx:0,parentParaIdx:8,paraIdx:0,controlIdx:0,cellIdx:1,cellParaIdx:0,
  cellPath:[{}],text:'관측지 비교',x:15,y:25,w:60,h:15}
const subtitle={...cell,text:'같은 칸의 설명',y:50,cellParaIdx:1,paraIdx:1}
const caption={secIdx:0,paraIdx:9,x:35,y:100,w:120,h:12,text:'<표 2> 관측지별 모의 예약'}
const edits=[{page:3,paragraph:8,cell:1,part:0,before:cell.text,after:'관측지별 예약 실적'},
  {page:3,paragraph:9,before:caption.text,after:'<표 2> 예약·매출 현황'}]
const before=[cell,subtitle,caption]
const after=[{...cell,text:edits[0].after,w:120},subtitle,{...caption,text:edits[1].after}]
const mock=(runs,controls=[table])=>({
  pageCount:()=>12,
  getPageInfo:()=>JSON.stringify({width:800,height:1100}),
  getPageTextLayout:i=>JSON.stringify({runs:i===2?runs:[]}),
  getPageControlLayout:()=>JSON.stringify({controls}),
})

test('a longer title can fit alongside another annotated change',()=>{
  verifyPositions(mock(before),mock(after),edits)
  assert.throws(()=>verifyPositions(mock(before),mock(after),[{...edits[0],page:2}]))
  assert.throws(()=>verifyPositions(mock(before),mock(after),[{...edits[0],part:1}]))
  assert.throws(()=>verifyPositions(mock(before),mock(after),[{...edits[0],after:'잘못된 값'}]))
})
test('overflow, overlap and displacement prevent committing the entire batch',()=>{
  for(const props of [{w:150},{y:41},{x:-10},{y:91},{cellIdx:2},{cellPath:[{},{}]}]){
    assert.throws(()=>verifyPositions(mock(before),mock([{...after[0],...props},subtitle,after[2]]),edits))
  }
  assert.throws(()=>verifyPositions(mock(before),mock(after,[{...table,y:80}]),edits))
  assert.throws(()=>verifyPositions(mock(before),mock(after,[table,{type:'image',x:110,y:20,w:30,h:30}]),edits))
  assert.throws(()=>verifyPositions(mock(before),mock(after.map((r,i)=>i===2?{...r,y:75}:r)),edits))
  assert.throws(()=>verifyPositions(mock(before),{...mock(after),pageCount:()=>13},edits))
})

