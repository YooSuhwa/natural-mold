const test = require('node:test')
const assert = require('node:assert/strict')
const {execFileSync} = require('node:child_process')
const XLSX = require('xlsx')

function read(sheet, address) {
  const book = XLSX.utils.book_new()
  XLSX.utils.book_append_sheet(book, sheet, 'Data')
  return JSON.parse(execFileSync(process.execPath, [require.resolve('./read-sheet.cjs'), 'Data', address], {
    input: XLSX.write(book, {type:'buffer', bookType:'xlsx'})
  }))
}

test('a formula without a cached result is neither a blank nor zero', () => {
  const sheet = XLSX.utils.aoa_to_sheet([[10], [20], [0]])
  sheet.A3 = {t:'n', f:'SUM(A1:A2)'}
  sheet['!rows'] = [null, {hidden:true}]
  const result = read(sheet, 'A1:A4')
  assert.equal(result.sum, null)
  assert.equal(result.hidden, 1)
  assert.equal(result.blanks, 1)
  assert.equal(result.formulas, 1)
  assert.deepEqual(result.values[2].values, [{status:'uncalculated'}])
  assert.deepEqual(result.values[3].values, [''])
})

test('aggregate includes rows outside the sample and the last row', () => {
  const sheet = XLSX.utils.aoa_to_sheet(Array.from({length:120}, (_, i)=>[i+1]))
  const result = read(sheet, 'A1:A120')
  assert.equal(result.sum, 7260)
  assert.equal(result.rows, 120)
  assert.deepEqual(result.values.at(-1), {row:120, values:['120']})
})
