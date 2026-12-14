import JSZip from 'jszip'
import { createRoot } from 'react-dom/client'
import { flushSync } from 'react-dom'
import { BarChart } from '../apps/sheets/src/renderer/ChartOnly.tsx'
import { assertZipInflatesWithinLimits } from '../packages/zip-gate/src/index.ts'

function check(valid) {
  if (!valid) throw Error()
}
const find = (node, name) => Array.from(node.getElementsByTagNameNS('*', name))
function one(node, name) {
  const matches = find(node, name)
  check(matches.length === 1)
  return matches[0]
}
const value = (node, name) => one(node, name).textContent
async function parse(bytes) {
  check(bytes instanceof ArrayBuffer && bytes.byteLength && bytes.byteLength <= 4 * 1024 ** 2)
  const raw = new Uint8Array(bytes)
  await assertZipInflatesWithinLimits(raw, {
    maxParts: 1024,
    maxPartBytes: 4 * 1024 ** 2,
    maxTotalBytes: 24 * 1024 ** 2,
  })
  const zip = await JSZip.loadAsync(raw)
  check(Object.keys(zip.files).filter((k) => /^xl\/charts\/[^/]+\.xml$/i.test(k)).length === 1)
  async function read(path) {
    const xml = await zip
      .file('xl/' + path + (path.endsWith('.rels') ? '' : '.xml'))
      .async('string')
    check(!/<!DOCTYPE|<!ENTITY/i.test(xml))
    const root = new DOMParser().parseFromString(xml, 'application/xml')
    check(!find(root, 'parsererror').length)
    return root
  }
  async function related(node, rels, path) {
    const id = node.getAttributeNS(
      'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
      'id',
    )
    const links = find(await read(rels + '.xml.rels'), 'Relationship')
    const matches = links.filter((el) => el.getAttribute('Id') === id)
    check(
      id &&
        matches.length === 1 &&
        !matches[0].hasAttribute('TargetMode') &&
        matches[0].getAttribute('Target') === path + '.xml',
    )
    return read(path.replace(/^\.\.\//, ''))
  }
  const tab = one(await read('workbook'), 'sheet')
  const name = tab.getAttribute('name')
  check(
    name &&
      /^[가-힣a-zA-Z0-9 _-]{1,31}$/.test(name) &&
      (!tab.hasAttribute('state') || tab.getAttribute('state') === 'visible'),
  )
  const sheet = await related(tab, '_rels/workbook', 'worksheets/sheet1')
  check(!sheet.querySelector('[hidden="1"],[hidden="true"]'))
  const drawing = await related(
    one(sheet, 'drawing'),
    'worksheets/_rels/sheet1',
    '../drawings/drawing1',
  )
  const chart = await related(one(drawing, 'chart'), 'drawings/_rels/drawing1', '../charts/chart1')
  const bars = one(chart, 'barChart')
  const title = value(one(chart, 'title'), 't')
  check(
    title.length > 0 &&
      title.length <= 28 &&
      one(bars, 'barDir').getAttribute('val') === 'col' &&
      one(bars, 'grouping').getAttribute('val') === 'clustered',
  )
  const list = find(bars, 'ser')
  check(list.length >= 1 && list.length <= 2 && find(chart, 'ser').length === list.length)
  const cells = new Map()
  for (const cell of find(sheet, 'c')) {
    const ref = cell.getAttribute('r')
    check(ref && !cells.has(ref))
    cells.set(ref, cell)
  }
  function text(ref) {
    const c = cells.get(ref)
    check(c.getAttribute('t') === 'inlineStr' && !find(c, 'f').length)
    return value(c, 't')
  }
  const count = find(one(list[0], 'cat'), 'pt').length
  check(count >= 2 && count <= 12)
  const categoryRef = value(one(list[0], 'cat'), 'f')
  const bounds = /!\$A\$([1-9]\d{0,2}):\$A\$([1-9]\d{0,2})$/.exec(categoryRef)
  check(bounds)
  const start = Number(bounds[1])
  check(start >= 2 && start + count - 1 === Number(bounds[2]) && Number(bounds[2]) <= 200)
  const categories = Array.from({ length: count }, (_, i) => text('A' + (i + start)))
  check(new Set(categories).size === count && categories.every((c) => c.trim() && c.length <= 12))
  function cached(source, col) {
    const ref = value(source, 'f')
    const range = '!$' + col + '$' + start + ':$' + col + '$' + (start + count - 1)
    check(ref === "'" + name + "'" + range || ref === name + range)
    const pts = find(source, 'pt')
    check(pts.length === count && one(source, 'ptCount').getAttribute('val') === String(count))
    return pts.map((pt, i) => {
      check(pt.getAttribute('idx') === String(i))
      return value(pt, 'v')
    })
  }
  const seriesList = list.map((series, i) => {
    const col = 'BC'[i]
    const heading = text(col + (start - 1))
    check(heading.trim() && heading.length <= 12 && value(one(series, 'tx'), 'v') === heading)
    const refs = find(one(series, 'tx'), 'f')
    if (refs.length) {
      const ref = value(one(series, 'tx'), 'f')
      const cell = '!$' + col + '$' + (start - 1)
      check(ref === name + cell || ref === "'" + name + "'" + cell)
    }
    check(cached(one(series, 'cat'), 'A').every((val, k) => val === categories[k]))
    const values = cached(one(series, 'val'), col).map((val, k) => {
      const cell = cells.get(col + (k + start))
      check(!find(cell, 'f').length && (!cell.hasAttribute('t') || cell.getAttribute('t') === 'n'))
      const n = Number(val)
      check(
        Number.isSafeInteger(n) &&
          Math.abs(n) <= 1e12 &&
          String(n) === val &&
          value(cell, 'v') === val,
      )
      return n
    })
    const swatch = find(series, 'srgbClr')[0]?.getAttribute('val')
    const color = /^[A-Fa-f0-9]{6}$/.test(swatch ?? '') ? '#' + swatch : ['#4472c4', '#cd531c'][i]
    return { name: heading, categories, values, color }
  })
  return { title, seriesList }
}

window.addEventListener('message', async function receive(event) {
  if (event.source !== parent || event.ports.length !== 1) return
  window.removeEventListener('message', receive)
  const port = event.ports[0]
  const main = document.querySelector('main')
  try {
    const { title, seriesList } = await parse(event.data)
    const root = createRoot(main)
    flushSync(() =>
      root.render(
        <>
          <strong>{title}</strong>
          <div>
            {seriesList.map((s, i) => (
              <span key={i}>
                <b style={{ color: s.color }}>■ </b>
                {s.name}
              </span>
            ))}
          </div>
          <BarChart seriesList={seriesList} isHorizontal={false} dataLabels="value" />
        </>,
      ),
    )
    const expected = seriesList[0].categories.flatMap((_, k) => seriesList.map((s) => s.values[k]))
    const labels = main.querySelectorAll('.data-label')
    check(
      labels.length === expected.length &&
        expected.every((n, i) => labels[i].textContent === n.toLocaleString('en-US')),
    )
    check(main.querySelectorAll('rect').length === expected.length)
    port.postMessage(true)
  } catch {
    main.replaceChildren()
    port.postMessage(false)
  }
})
