// Build a standalone, offline-installable package from a prepared GenOffice checkout.
import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { createRequire } from 'node:module'
import { copyFileSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

const repo = resolve(process.argv[2])
const revision = '347d901290cd7bd946ab7aadb4aeac8df9d862b1'
const temp = mkdtempSync(join(tmpdir(), 'moldy-text-'))
const upstream = name => execFileSync('git', ['-C', repo, 'show', revision + ':' + name])
const sha = data => createHash('sha256').update(data).digest('hex')
try {
  const require = createRequire(join(repo, 'package.json'))
  const { buildSync } = require('esbuild')
  for (const [name, expected] of Object.entries({
    'PlainTextEditor.tsx': 'c26ddbef6958fe5eaa8833c7dbb2f7bc960db246bfb4294d658904d7a4543a21',
    'plain-find.ts': '1697ba70b796f5970006a352c73013c5ccdbdefa264eced43387060d15e5ac07',
  })) {
    const data = upstream('apps/markdown/src/renderer/source/' + name)
    if (sha(data) !== expected) throw Error('Source mismatch ' + name)
    writeFileSync(join(temp, name), data)
  }
  copyFileSync(new URL('text.jsx', import.meta.url), join(temp, 'text.jsx'))
  const result = buildSync({
    absWorkingDir: temp, entryPoints: ['text.jsx'], nodePaths: [join(repo, 'node_modules')],
    bundle: true, minify: true, jsx: 'automatic', platform: 'browser', format: 'iife',
    outfile: 'text.js', metafile: true, legalComments: 'inline',
  })
  const notices = new Set()
  for (const file of Object.keys(result.metafile.inputs)) {
    const [pkg] = file.split('node_modules/').slice(-1)
    if (!file.includes('node_modules/')) continue
    const name = pkg.split('/').slice(0, pkg.startsWith('@') ? 2 : 1).join('/')
    const dir = join(repo, 'node_modules', name)
    const license = ['LICENSE', 'LICENSE.md', 'LICENSE.txt', 'LICENSE-MIT'].map(key => {
      try { return readFileSync(join(dir, key), 'utf8') } catch { return '' }
    }).find(Boolean)
    if (!license) throw Error('Missing license ' + name)
    notices.add(name + '\n' + license)
  }
  for (const name of ['LICENSE', 'NOTICE']) writeFileSync(join(temp, name), upstream(name))
  writeFileSync(join(temp, 'THIRD-PARTY-NOTICES.txt'), [...notices].sort().join('\n\n'))
  writeFileSync(join(temp, 'package.json'), JSON.stringify({
    name: '@moldy/document-text', version: '0.14.625-1', license: 'Apache-2.0',
    files: ['text.js','NOTICE','THIRD-PARTY-NOTICES.txt'], upstream: revision,
  }))
  console.log(sha(readFileSync(join(temp, 'text.js'))))
  execFileSync('npm', ['pack','--ignore-scripts','--pack-destination',process.cwd()], { cwd:temp, stdio:'inherit' })
} finally {
  rmSync(temp, { recursive: true })
}
