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

it.each([
  [0.7, '#CFC5FE'],
  [0.849, '#CFC5FE'],
  [0.85, '#DCFF52'],
  [0.66, '#F0F5FF'],
  [undefined, undefined],
])('uses cached numeric values for relative conditional fills %s', (ratio, expected) => {
  const file = (xml: string) => ({ content: new TextEncoder().encode(xml) })
  const files = {
    'xl/styles.xml': file(
      `<styleSheet xmlns="${ns}"><dxfs>${['DCFF52', 'CFC5FE', 'F0F5FF'].map((rgb) => `<dxf><fill><patternFill patternType="solid"><fgColor rgb="FF${rgb}"/></patternFill></fill></dxf>`).join('')}</dxfs></styleSheet>`,
    ),
    'xl/worksheets/sheet1.xml': file(
      `<worksheet xmlns="${ns}"><conditionalFormatting sqref="D6:D13 G6:G13">${['$G6&gt;=0.85', 'AND($G6&gt;=0.7,$G6&lt;0.85)', '$G6&lt;0.7'].map((test, i) => `<cfRule type="expression" dxfId="${i}" priority="${i + 1}"><formula>${test}</formula></cfRule>`).join('')}</conditionalFormatting></worksheet>`,
    ),
  }
  const result = sheetFormat({ SheetNames: ['분석'], files }, [['', '', '', '']], {
    range: { s: { r: 8, c: 3 }, e: { r: 8, c: 6 } },
    cellAt: ({ r, c }) => ({
      address: 'DEFG'[c - 3] + (r + 1),
      cell: { v: c === 6 ? ratio : 96, t: 'n' },
    }),
  })
  expect(result[0].map((c) => c.style?.backgroundColor)).toEqual([
    expected,
    undefined,
    undefined,
    expected,
  ])
})

it('keeps the font colour of a conditional fill over a dark background', () => {
  const xml = (s: string) => ({ content: new TextEncoder().encode(s) })
  const files = {
    'xl/styles.xml': xml(
      `<styleSheet xmlns="${ns}"><dxfs><dxf><font><color rgb="FFFFFFFF"/></font><fill><patternFill><bgColor rgb="FF7C3AED"/></patternFill></fill></dxf></dxfs></styleSheet>`,
    ),
    'xl/worksheets/sheet1.xml': xml(
      `<worksheet xmlns="${ns}"><conditionalFormatting sqref="A1"><cfRule type="expression" dxfId="0" priority="1"><formula>A1&gt;=0.7</formula></cfRule></conditionalFormatting></worksheet>`,
    ),
  }
  const result = sheetFormat({ SheetNames: ['분석'], files }, [['80%']], {
    range: { s: { r: 0, c: 0 }, e: { r: 0, c: 0 } },
    cellAt: () => ({ address: 'A1', cell: { v: 0.8, t: 'n' } }),
  })
  expect(result[0][0].style).toMatchObject({ backgroundColor: '#7C3AED', color: '#FFFFFF' })
})

it('updates letter-grade colours without collapsing spaces or executing formulas', () => {
  const xml = (s: string) => ({ content: new TextEncoder().encode(s) })
  const files = {
    'xl/styles.xml': xml(
      '<styleSheet xmlns="' +
        ns +
        '"><dxfs><dxf><font><color rgb="FFC6F432"/></font><fill><patternFill><bgColor rgb="FF10132C"/></patternFill></fill></dxf></dxfs></styleSheet>',
    ),
    'xl/worksheets/sheet1.xml': xml(
      '<worksheet xmlns="' +
        ns +
        '"><conditionalFormatting sqref="L12:L15"><cfRule type="expression" dxfId="0" priority="1"><formula>$L12="A 최적"</formula></cfRule></conditionalFormatting></worksheet>',
    ),
  }
  const grades = ['A 최적', 'B 양호', 'a 최적', 'A최적']
  const read = () =>
    sheetFormat(
      { SheetNames: ['운행분석'], files },
      grades.map((g) => [g]),
      {
        range: { s: { r: 11, c: 11 }, e: { r: 14, c: 11 } },
        cellAt: ({ r }) => ({ address: 'L' + (r + 1), cell: { v: grades[r - 11], t: 's' } }),
      },
    ).map((row) => row[0].style?.backgroundColor)
  expect(read()).toEqual(['#10132C', undefined, '#10132C', undefined])
  grades[1] = 'A 최적'
  expect(read()[1]).toBe('#10132C')
})

it.each([
  ['$J14&gt;=$E$10', 0.9, 0.85, '#C5F23A'],
  ['$J14&gt;=$E$10', 0.9, 0.95, undefined],
  ['$J14&gt;=E$10', 0.85, 0.85, '#C5F23A'],
  ['$J14&gt;=$E$10', 0.9, undefined, undefined],
  ['$J14&gt;=$E$10', 0.9, '0.85', undefined],
  ['$J14&gt;=$E$10', 0.9, NaN, undefined],
  ['$J14&gt;=압축!E10', 0.9, 0.85, undefined],
  ['AND($J14&gt;=$H$10,$J14&lt;$E$10)', 0.825, 0.85, '#C5F23A'],
  ['AND($J14&gt;=$H$10,$J14&lt;$E$10)', 0.65, 0.85, undefined],
  ['J14&gt;=E14', 0.9, 0.85, '#C5F23A'],
  ['J14&gt;=$XFE$10', 0.9, 0.85, undefined],
] as const)('compares a rate with sheet thresholds %s %s %s', (expr, rate, limit, expected) => {
  const file = (xml: string) => ({ content: new TextEncoder().encode(xml) })
  const files = {
    'xl/styles.xml': file(
      `<styleSheet xmlns="${ns}"><dxfs><dxf><fill><patternFill><fgColor rgb="FFC5F23A"/></patternFill></fill></dxf></dxfs></styleSheet>`,
    ),
    'xl/worksheets/sheet1.xml': file(
      `<worksheet xmlns="${ns}"><conditionalFormatting sqref="J14:J21"><cfRule type="expression" dxfId="0" priority="1"><formula>${expr}</formula></cfRule></conditionalFormatting></worksheet>`,
    ),
  }
  const result = sheetFormat({ SheetNames: ['분석'], files }, [['']], {
    range: { s: { r: 16, c: 9 }, e: { r: 16, c: 9 } },
    cellAt: ({ r, c }) => {
      expect(c).toBeLessThan(16384)
      const address = String.fromCharCode(c + 65) + (r + 1)
      const v =
        address === 'J17'
          ? rate
          : address === 'H10'
            ? 0.7
            : address === (expr === 'J14&gt;=E14' ? 'E17' : 'E10')
              ? limit
              : undefined
      return { address, cell: { t: typeof v === 'string' ? 's' : 'n', v } }
    },
  })
  expect(result[0][0].style?.backgroundColor).toBe(expected)
})

it.each([
  ['C', '1', '#8A8FB0', '#F3F4FA'],
  ['C', '0', '#8A8FB0', '#DDDDDD'],
  ['B', '1', '#141A45', '#DDDDDD'],
] as const)(
  'keeps independent conditional text and fill for %s with stopIfTrue %s',
  (grade, stop, ink, fill) => {
    const file = (text: string) => ({ content: new TextEncoder().encode(text) })
    const files = {
      'xl/styles.xml': file(
        `<styleSheet xmlns="${ns}"><dxfs><dxf><font><color rgb="008A8FB0"/></font></dxf><dxf><fill><patternFill><fgColor rgb="FFDDDDDD"/></patternFill></fill></dxf></dxfs></styleSheet>`,
      ),
      'xl/worksheets/sheet1.xml': file(
        `<worksheet xmlns="${ns}"><sheetData><row><c r="L16" s="0"/></row></sheetData>
        <conditionalFormatting sqref="L15:L22">
          <cfRule type="expression" priority="1" dxfId="0" stopIfTrue="${stop}"><formula>$L15="C"</formula></cfRule>
          <cfRule type="expression" priority="2" dxfId="1"><formula>$L15&lt;&gt;"A"</formula></cfRule>
        </conditionalFormatting></worksheet>`,
      ),
    }
    const result = sheetFormat(
      {
        SheetNames: ['분석'],
        files,
        Styles: { CellXf: [{ fontId: 0 }], Fonts: [{ color: { rgb: '141A45' } }] },
      },
      [[grade]],
      {
        range: { s: { r: 15, c: 11 }, e: { r: 15, c: 11 } },
        cellAt: () => ({
          address: 'L16',
          cell: { t: 's', v: grade, s: { patternType: 'solid', fgColor: { rgb: 'F3F4FA' } } },
        }),
      },
    )
    expect(result[0][0].style).toMatchObject({ color: ink, backgroundColor: fill })
  },
)

it.each([
  ['plain', 90],
  ['wrap', 0],
  ['formula', 0],
  ['number', 0],
  ['painted', 0],
  ['merged', 0],
  ['value', 0],
  ['hidden-width', 0],
  ['different-style', 0],
] as const)('only lets a left-aligned title use empty neighbours with room (%s)', (mode, extra) => {
  const files = { 'xl/worksheets/sheet1.xml': { content: new TextEncoder().encode(valid) } }
  const result = sheetFormat(
    {
      SheetNames: ['분석'],
      files,
      Styles: { CellXf: [{}, { alignment: { horizontal: 'left', wrapText: mode === 'wrap' } }] },
    },
    [['A very long title', mode === 'value' ? 'occupied' : '', 'End']],
    {
      range: { s: { r: 0, c: 0 }, e: { r: 0, c: 2 } },
      widths: [80, mode === 'hidden-width' ? undefined : 90, 110],
      merges: mode === 'merged' ? [{ s: { r: 0, c: 0 }, e: { r: 0, c: 1 } }] : [],
      cellAt: ({ c }) => ({
        address: 'ABC'[c] + '1',
        cell:
          c === 0
            ? mode === 'number'
              ? { t: 'n', v: 42 }
              : { t: 's', v: 'A very long title' }
            : mode === 'formula'
              ? { t: 'str', v: '', f: 'IF(TRUE,"","")' }
              : mode === 'painted'
                ? { t: 'z', s: { patternType: 'solid', fgColor: { rgb: '101030' } } }
                : mode === 'different-style'
                  ? { t: 'z', s: { patternType: 'gray125' } }
                  : undefined,
      }),
    },
  )
  expect(result[0][0].overflowStyle?.maxWidth).toBe(extra ? `calc(100% + ${extra}px)` : undefined)
})
