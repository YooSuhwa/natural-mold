import { execFileSync } from 'node:child_process'
import { createHash } from 'node:crypto'
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'

export function installEngine(name, input) {
  if (!['slides', 'text', 'word', 'chart'].includes(name)) throw Error('Unknown engine')
  const archive = resolve(input)
  const pin = JSON.parse(
    readFileSync(new URL('../../frontend/src/lib/api/' + name + '-engine.json', import.meta.url)),
  )
  const sha = (file) => createHash('sha256').update(readFileSync(file)).digest('hex')
  if (sha(archive) !== pin.archive) throw Error('Unapproved engine package')
  const temp = mkdtempSync(join(tmpdir(), 'moldy-install-'))
  try {
    execFileSync(
      'npm',
      [
        'install',
        '--prefix',
        temp,
        '--ignore-scripts',
        '--offline',
        '--no-audit',
        '--no-fund',
        archive,
      ],
      { cwd: temp, stdio: 'inherit' },
    )
    const source = join(temp, 'node_modules/@moldy/document-' + name)
    if (sha(join(source, name + '.js')) !== pin.script) throw Error('Unexpected engine build')
    const dest = new URL(
      '../../frontend/public/document-engines/' + pin.build + '/',
      import.meta.url,
    )
    mkdirSync(dest, { recursive: true })
    for (const file of ['LICENSE', 'NOTICE', 'THIRD-PARTY-NOTICES.txt', name + '.js']) {
      copyFileSync(join(source, file), new URL(file, dest))
    }
  } finally {
    rmSync(temp, { recursive: true })
  }
}
