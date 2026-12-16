import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'vitest'
import { documentViewers } from './document-viewers.mjs'

test('activates matching viewer scripts independently and respects explicit off', (t) => {
  const root = mkdtempSync(join(tmpdir(), 'viewers-'))
  t.onTestFinished(() => rmSync(root, { recursive: true, force: true }))
  mkdirSync(join(root, 'src/lib/api'), { recursive: true })
  for (const name of ['word', 'slides', 'chart']) {
    const key = 'NEXT_PUBLIC_MOLDY_' + name.toUpperCase()
    const dir = join(root, 'public/document-engines', name)
    mkdirSync(dir, { recursive: true })
    const script = createHash('sha256').update(name).digest('hex')
    writeFileSync(
      join(root, 'src/lib/api', name + '-engine.json'),
      JSON.stringify({ build: name, script }),
    )
    assert.equal(documentViewers(root, {})[key], 'false')
    writeFileSync(join(dir, name + '.js'), 'tampered')
    assert.equal(documentViewers(root, { [key]: 'true' })[key], 'false')
    writeFileSync(join(dir, name + '.js'), name)
    assert.equal(documentViewers(root, {})[key], 'true')
    assert.equal(documentViewers(root, { [key]: 'false' })[key], 'false')
    assert.equal(documentViewers(root, { DOCUMENT_EDITOR_BUILD: 'off' })[key], 'false')
  }
})
