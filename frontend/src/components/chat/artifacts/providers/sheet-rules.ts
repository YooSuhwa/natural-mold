import { SaxesParser } from 'saxes'
type Pos = { r: number; c: number }
type Rule = {
  start: Pos
  end: Pos
  anchor: Pos
  priority: number
  fill?: string
  stop: boolean
  ink?: string
  tests: string[]
}
type Attrs = Record<string, string>

function parse(
  bytes: Uint8Array,
  open: (key: string, attrs: Attrs) => void,
  end?: (key: string, text: string) => void,
) {
  if (bytes.length > 2 * 1024 * 1024) throw Error()
  const xml = new TextDecoder().decode(bytes)
  if (/<!DOCTYPE|<!ENTITY/i.test(xml)) throw Error()
  const parser = new SaxesParser({ xmlns: true }),
    path: string[] = []
  let text = ''
  parser.on('opentag', ({ local, uri, attributes }) => {
    path.push(
      [
        'http://schemas.openxmlformats.org/spreadsheetml/2006/main',
        'http://purl.oclc.org/ooxml/spreadsheetml/main',
      ].includes(uri)
        ? local
        : '?',
    )
    if (path.length > 64) throw Error()
    text = ''
    if (local === 'c' || local === 'row') return
    open(
      path.join('/'),
      Object.fromEntries(Object.entries(attributes).map(([k, v]) => [k, v.value])),
    )
  })
  parser.on('text', (chunk) => {
    text += chunk
  })
  parser.on('closetag', () => {
    if (end && path.at(-1) === 'formula') end(path.join('/'), text)
    path.pop()
  })
  parser.write(xml).close()
}
function position(col: string, row: string) {
  return { c: [...col].reduce((c, x) => c * 26 + x.charCodeAt(0) - 64, 0) - 1, r: Number(row) - 1 }
}
function point(s: string) {
  const m = /^([A-Z]{1,3})([1-9]\d{0,6})$/.exec(s)
  if (!m) throw Error()
  return position(m[1], m[2])
}

function rules(styles: Uint8Array, sheet: Uint8Array) {
  const inks = new Map<number, string>()
  const colors: string[] = [],
    rules: Rule[] = []
  const base = 'styleSheet/dxfs/dxf'
  parse(styles, (path, attr) => {
    if (path === base) colors.push('')
    if (path === base + '/font/color' && /^(?:FF|00)?[\da-f]{6}$/i.test(attr.rgb))
      inks.set(colors.length - 1, '#' + attr.rgb.slice(-6))
    if (
      (path === base + '/fill/patternFill/fgColor' ||
        path === base + '/fill/patternFill/bgColor') &&
      /^(?:FF|00)?[\da-f]{6}$/i.test(attr.rgb) &&
      !colors.at(-1)
    )
      colors[colors.length - 1] = '#' + attr.rgb.slice(-6)
  })
  const group = 'worksheet/conditionalFormatting'
  let refs: string[] = [],
    attr: Attrs = {}
  parse(
    sheet,
    (key, a) => {
      if (key === group) refs = a.sqref.trim().split(/\s+/)
      if (key === group + '/cfRule') attr = a
    },
    (key, text) => {
      if (
        key !== group + '/cfRule/formula' ||
        attr.type !== 'expression' ||
        (!colors[Number(attr.dxfId)] && !inks.has(Number(attr.dxfId))) ||
        text.length > 160
      )
        return
      const expr = text.toUpperCase().trim().replace(/^=/, '')
      const tests = expr.includes('"')
        ? [expr]
        : (/^AND\(([^()]+)\)$/.exec(expr.replace(/\s/g, ''))?.[1].split(',') ?? [
            expr.replace(/\s/g, ''),
          ])
      if (refs.length + rules.length > 128 || tests.length > 4) throw Error()
      for (const ref of refs) {
        const [a, b = a] = ref.split(':')
        rules.push({
          start: point(a),
          end: point(b),
          anchor: point(refs[0].split(':')[0]),
          priority: Number(attr.priority),
          stop: attr.stopIfTrue === '1' || attr.stopIfTrue === 'true',
          fill: colors[Number(attr.dxfId)] || undefined,
          ink: inks.get(Number(attr.dxfId)),
          tests,
        })
      }
    },
  )
  return rules.sort((a, b) => a.priority - b.priority)
}
function comparedCell(ref: string, at: Pos, base: Pos, read: (pos: Pos) => unknown) {
  const m = /^(\$?)([A-Z]{1,3})(\$?)([1-9]\d{0,6})$/.exec(ref)
  if (!m) return
  const p = position(m[2], m[4])
  if (!m[1]) p.c += at.c - base.c
  if (!m[3]) p.r += at.r - base.r
  if (p.c < 0 || p.c >= 16384 || p.r < 0 || p.r >= 1048576) return
  return read(p)
}

function match(expr: string, at: Pos, base: Pos, read: (pos: Pos) => unknown) {
  const match = /^(\$?[A-Z]{1,3}\$?[1-9]\d{0,6})\s*(>=|<=|<>|=|<|>)\s*(.+)$/.exec(expr)
  if (!match) return false
  const [, ref, operator, value] = match
  const x = comparedCell(ref, at, base, read)
  const label = /^"([^"]{1,80})"$/.exec(value)
  if (label) {
    if (typeof x !== 'string') return false
    const equal = x.toUpperCase() === label[1]
    return (operator === '=' && equal) || (operator === '<>' && !equal)
  }
  if (typeof x !== 'number' || !Number.isFinite(x)) return false
  const literal = /^(-?\d+(?:\.\d+)?)(%?)$/.exec(value)
  const y = literal
    ? Number(literal[1]) / (literal[2] ? 100 : 1)
    : comparedCell(value, at, base, read)
  if (typeof y !== 'number' || !Number.isFinite(y)) return false
  return (
    { '>=': x >= y, '<=': x <= y, '<>': x !== y, '=': x === y, '>': x > y, '<': x < y } as Record<
      string,
      boolean
    >
  )[operator]
}

export function conditionalFill(
  styles: Uint8Array | undefined,
  sheet: Uint8Array | undefined,
  read: (p: Pos) => unknown,
) {
  if (!styles || !sheet) return
  try {
    const checks = rules(styles, sheet)
    return (at: Pos) => {
      let fill: string | undefined
      let ink: string | undefined
      for (const rule of checks) {
        const { start, end, anchor, tests } = rule
        const inside = at.c >= start.c && at.c <= end.c && at.r >= start.r && at.r <= end.r
        if (!inside || !tests.every((test) => match(test, at, anchor, read))) continue
        fill ??= rule.fill
        ink ??= rule.ink
        if (rule.stop || (fill && ink)) break
      }
      return fill || ink ? { fill, ink } : undefined
    }
  } catch {
    return
  }
}
