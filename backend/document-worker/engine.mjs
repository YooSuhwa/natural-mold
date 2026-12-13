import { readFileSync } from 'node:fs'
import { parse } from 'kordoc'

const suffix = process.argv[2]
const pages = process.argv.slice(3).map(Number)
const data = readFileSync(0)
if (data.length > 20 * 1024 ** 2 || pages.length > 8 ||
    pages.some(n => !Number.isInteger(n) || n < 1 || n > 100000)) {
  throw new Error('Invalid input')
}

async function read() {
  const pdf = suffix === '.pdf'
  const result = await parse(data, {
    images: false,
    ocr: pdf && pages.length > 0,
    ...(pages.length ? { pages: pages.join(',') } : {}),
  })
  if (!result.success || result.fileType !== suffix.slice(1)) {
    throw new Error('Unexpected document type')
  }
  const warnings = result.warnings ?? []
  if (!pdf) {
    const text = result.markdown.slice(0, 2000000)
    return { text, warnings: warnings.length + Number(text.length < result.markdown.length) }
  }
  if (pages.length && warnings.some(w => w.code === 'OCR_FAILED')) process.exit(78)
  const native = {}
  for (const {pageNumber, markdown} of result.pages ?? []) {
    if (pages.length && !pages.includes(pageNumber)) continue
    const text = markdown.replace(/!\[image\]\(image_\d+\.\w+\)/g, '').trim()
    if (text) native[pageNumber] = text
  }
  return { text: JSON.stringify(native), warnings: 0 }
}

const output = JSON.stringify(await read())
if (Buffer.byteLength(output) > 32 * 1024 ** 2) throw new Error('Result too large')
process.stdout.write(output)
