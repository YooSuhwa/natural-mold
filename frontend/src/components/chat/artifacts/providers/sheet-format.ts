import type { CSSProperties } from 'react'
import { conditionalFill } from './sheet-rules'
import { SaxesParser } from 'saxes'

export type GridCell = {
  formula?: string
  colSpan?: number
  rowSpan?: number
  overflowStyle?: CSSProperties
  skip?: boolean
  style?: CSSProperties
}
type Position = { c: number; r: number }
type Region = { s: Position; e: Position }
type DisplayCell = {
  v?: unknown
  f?: string
  t?: string
  s?: { patternType?: string; fgColor?: { rgb?: string } }
}
type SheetData = {
  range: Region
  merges?: Region[]
  widths?: (number | undefined)[]
  cellAt: (position: Position) => { address: string; cell?: DisplayCell }
}
type FileStyles = {
  SheetNames: string[]
  files?: Record<string, { content?: Uint8Array }>
  Styles?: {
    CellXf?: {
      fontId?: number
      alignment?: { horizontal?: string; wrapText?: boolean; shrinkToFit?: boolean }
    }[]
    Fonts?: { color?: { rgb?: string }; bold?: number; sz?: number }[]
  }
}

function color(rgb?: string) {
  return typeof rgb === 'string' && /^(?:FF)?[0-9a-f]{6}$/i.test(rgb)
    ? '#' + rgb.slice(-6)
    : undefined
}

function cellFonts(book: FileStyles) {
  const byAddress = new Map<string, number>()
  const bytes = book.files?.['xl/worksheets/sheet1.xml']?.content
  if (book.SheetNames.length !== 1 || !bytes || bytes.length > 2 * 1024 * 1024 || !book.Styles)
    return byAddress
  const xml = new TextDecoder().decode(bytes)
  if (/<!DOCTYPE|<!ENTITY/i.test(xml)) return byAddress
  const parser = new SaxesParser({ xmlns: true })
  const path: string[] = []
  parser.on('opentag', ({ local, uri, attributes }) => {
    const sheetNamespace =
      uri === 'http://schemas.openxmlformats.org/spreadsheetml/2006/main' ||
      uri === 'http://purl.oclc.org/ooxml/spreadsheetml/main'
    path.push(sheetNamespace ? local : '')
    if (path.length > 64) throw new Error('Nested worksheet data')
    if (
      local !== 'c' ||
      path.length !== 4 ||
      path.join('/') !== 'worksheet/sheetData/row/c' ||
      byAddress.size >= 10000
    )
      return
    const ref = attributes.r?.value
    const id = attributes.s?.value
    if (ref && id && /^[A-Z]{1,3}[1-9][0-9]{0,6}$/.test(ref) && /^[0-9]{1,5}$/.test(id))
      byAddress.set(ref, Number(id))
  })
  parser.on('closetag', () => path.pop())
  try {
    parser.write(xml).close()
  } catch {
    byAddress.clear()
  }
  return byAddress
}

export function sheetFormat(
  book: FileStyles,
  rows: string[][],
  { range, merges: merged = [], widths, cellAt }: SheetData,
) {
  if (!rows.length || rows.length > 200) return []
  const cols = Math.max(...rows.map((r) => r.length))
  if (range.e.r - range.s.r + 1 !== rows.length || cols > 50) return []
  const styles = cellFonts(book)
  const pick =
    book.SheetNames.length === 1
      ? conditionalFill(
          book.files?.['xl/styles.xml']?.content,
          book.files?.['xl/worksheets/sheet1.xml']?.content,
          (pos) => {
            const cell = cellAt(pos).cell
            return cell?.t === 'n' || cell?.t === 's' || cell?.t === 'str' ? cell.v : undefined
          },
        )
      : undefined
  const titles: Position[] = []
  const grid: GridCell[][] = rows.map((_, r) =>
    Array.from({ length: cols }, (_, c) => {
      const { address, cell } = cellAt({ r: r + range.s.r, c: c + range.s.c })
      if (!cell) return {}
      const index = styles.get(address)
      const xf = index === undefined ? undefined : book.Styles?.CellXf?.[index]
      const font = xf?.fontId === undefined ? undefined : book.Styles?.Fonts?.[xf.fontId]
      const align = xf?.alignment?.horizontal
      if (
        widths?.[c] &&
        cell.t === 's' &&
        !cell.f &&
        align === 'left' &&
        !xf?.alignment?.wrapText &&
        !xf?.alignment?.shrinkToFit &&
        rows[r][c]
      )
        titles.push({ r, c })
      const fill = cell.s?.patternType === 'solid' ? color(cell.s?.fgColor?.rgb) : undefined
      const style: CSSProperties = {
        textAlign:
          align === 'center' || align === 'left' || align === 'right'
            ? align
            : cell.t === 'n'
              ? 'right'
              : undefined,
        whiteSpace: cell.t === 'n' || cell.t === 'd' ? 'nowrap' : undefined,
        fontVariantNumeric: cell.t === 'n' ? 'tabular-nums' : undefined,
      }
      const ink = color(font?.color?.rgb)
      if (fill && ink && ink.toLowerCase() !== fill.toLowerCase()) {
        style.backgroundColor = fill
        style.color = ink
      }
      const highlight = pick?.({ r: r + range.s.r, c: c + range.s.c })
      if (highlight) {
        if (highlight.fill) style.backgroundColor = highlight.fill
        style.color = highlight.ink ?? ink ?? 'CanvasText'
      }
      if (font?.bold) style.fontWeight = 700
      if (font?.sz && Number.isFinite(font.sz))
        style.fontSize = Math.min(2, Math.max(1, font.sz / 11)) + 'em'
      return { style, formula: cell.f }
    }),
  )
  if (merged.length > rows.length * cols) return grid
  const taken = new Set<number>()
  for (const { s, e } of merged) {
    const top = s.r - range.s.r,
      left = s.c - range.s.c,
      bottom = e.r - range.s.r,
      right = e.c - range.s.c
    const fits = bottom < rows.length && right < cols
    if (
      !fits ||
      ![top, bottom, left, right].every(Number.isSafeInteger) ||
      top < 0 ||
      left < 0 ||
      bottom < top ||
      right < left
    )
      continue
    const inside: number[] = []
    let valid = true
    for (let r = top; r <= bottom && valid; r++)
      for (let c = left; c <= right; c++) {
        const idx = r * cols + c
        if (taken.has(idx) || ((r !== top || c !== left) && rows[r][c])) {
          valid = false
          break
        }
        inside.push(idx)
      }
    if (!valid) continue
    for (const idx of inside) {
      taken.add(idx)
      grid[Math.floor(idx / cols)][idx % cols].skip = true
    }
    Object.assign(grid[top][left], {
      skip: false,
      colSpan: right - left + 1,
      rowSpan: bottom - top + 1,
    })
  }
  if (widths) {
    for (const { r, c } of titles) {
      const title = grid[r][c]
      if (title.skip || title.colSpan) continue
      const current = cellAt({ r: r + range.s.r, c: c + range.s.c }).cell
      let extra = 0
      for (let i = c + 1; i < cols; i++) {
        const next = grid[r][i]
        const width = widths[i]
        if (!width || rows[r][i] || next.skip || next.colSpan || next.formula) break
        const adjacent = cellAt({ r: r + range.s.r, c: i + range.s.c }).cell
        if (
          (adjacent && adjacent.t !== 'z') ||
          current?.s?.patternType !== adjacent?.s?.patternType ||
          current?.s?.fgColor?.rgb !== adjacent?.s?.fgColor?.rgb ||
          title.style?.backgroundColor !== next.style?.backgroundColor
        )
          break
        extra += width
      }
      if (extra) {
        title.overflowStyle = {
          maxWidth: `calc(100% + ${extra}px)`,
          backgroundColor: title.style?.backgroundColor ?? 'var(--card)',
        }
      }
    }
  }
  return grid
}
