const XLSX = require('xlsx')
const fs = require('node:fs')
const [name, address] = process.argv.slice(2)
const range = XLSX.utils.decode_range(address)
if ((range.e.r - range.s.r + 1) * (range.e.c - range.s.c + 1) > 10000 ||
    range.e.r < range.s.r || range.e.c < range.s.c ||
    range.e.r > 1048575 || range.e.c > 16383) throw Error('Invalid range')
const book = XLSX.read(fs.readFileSync(0), { type: 'buffer', cellStyles: true, cellFormula:true, sheetStubs:true })
if (!book.SheetNames.includes(name)) throw Error('Unknown sheet')
const sheet = book.Sheets[name]
let sum = 0, numbers = 0, blanks = 0, hidden = 0, errors = 0, formulas = 0
const values = []
for(let r=range.s.r;r<=range.e.r;r++){
  if (sheet['!rows']?.[r]?.hidden) hidden++
  const row = []
  for(let c=range.s.c;c<=range.e.c;c++){
    const cell=sheet[XLSX.utils.encode_cell({r,c})]
    const pending = cell?.f && (cell.v == null || cell.t==='z' || cell.v==='')
    if (pending) formulas++
    else if (cell?.t === 'e') errors++
    else if (cell?.v == null || cell.t==='z') blanks++
    else if (cell.t==='n' && Number.isFinite(cell.v)) {numbers++; sum+=cell.v}
    if (row.length<16) row.push(pending ? {status:'uncalculated'} :
      cell?.t === 'e' ? {status:'error'} : String(cell?.v??'').slice(0,100))
  }
  if(values.length<10 || r === range.e.r) values.push({row:r+1,values:row})
}
process.stdout.write(JSON.stringify({sheet:name,address,rows:range.e.r-range.s.r+1,hidden,numbers,blanks,errors,formulas,
  sum:formulas||errors||!numbers?null:sum,values}))
