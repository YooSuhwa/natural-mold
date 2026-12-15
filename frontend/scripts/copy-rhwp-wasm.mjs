import { copyFile, cp, mkdir, readFile } from 'node:fs/promises'
import { dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const root = join(here, '..')
const source = join(root, 'node_modules', '@rhwp', 'core', 'rhwp_bg.wasm')
const targetDir = join(root, 'public', 'vendor', 'rhwp')
const target = join(targetDir, 'rhwp_bg.wasm')

await mkdir(targetDir, { recursive: true })
await copyFile(source, target)
console.log(`copied ${source} -> ${target}`)

const pdf = join(root, 'node_modules', 'pdfjs-dist')
const { version } = JSON.parse(await readFile(join(pdf, 'package.json'), 'utf8'))
const assets = join(root, 'public', 'vendor', 'pdfjs', version)
await mkdir(assets, { recursive: true })
await copyFile(join(pdf, 'build', 'pdf.worker.min.mjs'), join(assets, 'pdf.worker.min.mjs'))
for (const name of ['cmaps', 'standard_fonts', 'wasm', 'iccs', 'LICENSE']) {
  await cp(join(pdf, name), join(assets, name), { recursive: true })
}
