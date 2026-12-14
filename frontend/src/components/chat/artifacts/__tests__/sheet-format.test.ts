import { describe, it, expect } from 'vitest'
import { sheetFormat } from '../providers/sheet-format'

const ns = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
const valid =
  '<x:worksheet xmlns:x="' +
  ns +
  '"><x:sheetData><x:row><x:c r="A1" s="1"/></x:row></x:sheetData></x:worksheet>'

function firstStyle(xml: string) {
  return sheetFormat(
    {
      SheetNames: ['후보지'],
      files: { 'xl/worksheets/sheet1.xml': { content: new TextEncoder().encode(xml) } },
      Styles: {
        CellXf: [{}, { fontId: 0, alignment: { horizontal: 'center' } }],
        Fonts: [{ bold: 1, color: { rgb: 'FF003C3C' } }],
      },
    },
    [['제주']],
    {
      range: { s: { r: 0, c: 0 }, e: { r: 0, c: 0 } },
      cellAt: () => ({
        address: 'A1',
        cell: { t: 's', s: { patternType: 'solid', fgColor: { rgb: 'FFF7EED0' } } },
      }),
    },
  )[0][0].style
}
describe('OOXML worksheet formatting', () => {
  it('retains fonts, fills and alignment on actual spreadsheet cells', () => {
    expect(firstStyle(valid)).toMatchObject({
      textAlign: 'center',
      fontWeight: 700,
      color: '#003C3C',
      backgroundColor: '#F7EED0',
    })
  })
  it.each([
    ['a foreign namespace', valid.replace(ns, 'urn:unknown')],
    [
      'a hidden style in a comment',
      valid.replace('<x:c r="A1" s="1"/>', '<!-- <x:c r="A1" s="1"/> -->'),
    ],
    ['a malformed document', valid.slice(0, -1)],
    ['a DTD', '<!DOCTYPE x:worksheet>' + valid],
    ['a record outside sheetData', valid.replaceAll('sheetData', 'extLst')],
  ])('discards formatting from %s', (_, xml) => {
    const style = firstStyle(xml)
    expect(style).toBeDefined()
    expect(style?.color).toBeUndefined()
    expect(style?.fontWeight).toBeUndefined()
    expect(style?.textAlign).toBeUndefined()
  })
})
