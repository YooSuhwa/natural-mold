import type { CSSProperties } from 'react'
import type { WorkBook, WorkSheet } from 'xlsx'

export type GridCell = { colSpan?: number; rowSpan?: number; skip?: boolean; style?: CSSProperties }
type FileStyles = {
  files?: Record<string, { content?: Uint8Array }>
  Styles?: {
    CellXf?: { fontId?: number; alignment?: { horizontal?: string } }[]
    Fonts?: { color?: { rgb?: string }; bold?: number; sz?: number }[]
  }
}

function color(rgb?: string) {
  return typeof rgb === 'string' && /^(?:FF)?[0-9a-f]{6}$/i.test(rgb)
    ? '#' + rgb.slice(-6)
    : undefined
}

// SheetJS exposes fills on cells. Font and alignment are keyed by style ID in the sheet XML.
// Only correlate the default single-sheet part with its own cells, never external resources.
function cellFonts(book: WorkBook & FileStyles) {
  const byAddress = new Map<string, number>()
  const bytes = book.files?.['xl/worksheets/sheet1.xml']?.content
  if (book.SheetNames.length !== 1 || !bytes || bytes.length > 2 * 1024 * 1024 || !book.Styles)
    return byAddress
  const xml = new TextDecoder().decode(bytes)
  if (/<!DOCTYPE|<!ENTITY/i.test(xml)) return byAddress
  const doc = new DOMParser().parseFromString(xml, 'application/xml')
  for (const cell of doc.getElementsByTagNameNS('*', 'c')) {
    if (byAddress.size >= 10000) break
    const ref = cell.getAttribute('r')
    const id = cell.getAttribute('s')
    if (ref && id && /^[0-9]{1,5}$/.test(id)) byAddress.set(ref, Number(id))
  }
  return byAddress
}

export function sheetFormat(
  book: WorkBook & FileStyles,
  sheet: WorkSheet,
  rows: string[][],
  utils: typeof import('xlsx').utils,
) {
  const ref = sheet['!ref']
  if (!ref || !rows.length) return []
  const range = utils.decode_range(ref)
  const cols = Math.max(...rows.map((r) => r.length))
  // Omitted blank rows would shift coordinates. Prefer an unstyled grid over misplaced cells.
  if (range.e.r - range.s.r + 1 !== rows.length || cols > 50 || rows.length > 200) return []
  const styles = cellFonts(book)
  const grid: GridCell[][] = rows.map((_, r) =>
    Array.from({ length: cols }, (_, c) => {
      const address = utils.encode_cell({ r: r + range.s.r, c: c + range.s.c })
      const cell = sheet[address]
      if (!cell) return {}
      const index = styles.get(address)
      const xf = index === undefined ? undefined : book.Styles?.CellXf?.[index]
      const font = xf?.fontId === undefined ? undefined : book.Styles?.Fonts?.[xf.fontId]
      const align = xf?.alignment?.horizontal
      const fill = cell.s?.patternType === 'solid' ? color(cell.s?.fgColor?.rgb) : undefined
      const style: CSSProperties = {
        textAlign:
          align === 'center' || align === 'left' || align === 'right'
            ? align
            : cell.t === 'n'
              ? 'right'
              : undefined,
        whiteSpace: cell.t === 'n' ? 'nowrap' : undefined,
        fontVariantNumeric: cell.t === 'n' ? 'tabular-nums' : undefined,
      }
      const ink = color(font?.color?.rgb)
      if (fill && ink && ink.toLowerCase() !== fill.toLowerCase()) {
        style.backgroundColor = fill
        style.color = ink
      }
      if (font?.bold) style.fontWeight = 700
      if (font?.sz && Number.isFinite(font.sz))
        style.fontSize = Math.min(2, Math.max(1, font.sz / 11)) + 'em'
      return { style }
    }),
  )
  const merged = sheet['!merges'] ?? []
  if (merged.length > rows.length * cols) return grid
  const taken = new Set<number>()
  for (const { s, e } of merged) {
    const top = s.r - range.s.r,
      left = s.c - range.s.c,
      bottom = e.r - range.s.r,
      right = e.c - range.s.c
    if (bottom < top || right < left) continue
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
  return grid
}
