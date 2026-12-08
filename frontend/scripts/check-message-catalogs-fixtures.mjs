import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { test } from 'node:test'
import { fileURLToPath } from 'node:url'

const cli = fileURLToPath(new URL('./check-message-catalogs.mjs', import.meta.url))
const nested = { chat: { stop: '중지' } }
const prototypeKey = JSON.parse('{"__proto__":{"stop":"Stop"}}')
const invalidJson = Symbol('invalid JSON')
const examples = (items) => ({ agent: { new: { examples: { items } } } })
const validExample = { emoji: '🌱', label: 'Title', text: 'A prompt' }
const cases = [
  ['localized example prompts', examples([validExample]), examples([])],
  ['invalid raw field', examples([{ ...validExample, text: 5 }]), examples([]), /items\[0\]\.text/],
  ['raw field must stay an array', examples('Text'), examples([]), /ko\.json: .*items/],
  ['valid translations', { title: '제목', ...nested }, { chat: { stop: 'Stop' }, title: 'Title' }],
  ['missing English leaf', nested, { chat: {} }, /en\.json: chat\.stop/],
  ['missing Korean leaf', { chat: {} }, nested, /ko\.json: chat\.stop/],
  ['incompatible nodes', { chat: 'Chat' }, nested, /chat.*differ in type/],
  ['root array', [], [], /messages\/(ko|en)\.json/],
  ['null root', null, {}, /ko\.json/],
  ['scalar root', {}, 'Title', /en\.json/],
  ['prototype keys', prototypeKey, prototypeKey],
  ['missing prototype key', {}, { toString: 'Title' }, /ko\.json: toString/],
  ['nested prototype key', prototypeKey, {}, /en\.json: __proto__\.stop/],
  ['path collision', { 'a.b': 'A' }, { a: { b: 'B' } }, /en\.json: \["a\.b"\] is missing/],
  ['missing input', {}, undefined, /en\.json/],
  ['malformed input', invalidJson, {}, /ko\.json/],
  ...[[], 1, true, null].map((value) => [
    'invalid leaf ' + JSON.stringify(value),
    { chat: { stop: value } },
    { chat: { stop: value } },
    /messages\/(ko|en)\.json: chat\.stop/,
  ]),
]

for (const [name, ko, en, error] of cases) {
  test(name, async (t) => {
    const cwd = await mkdtemp(path.join(tmpdir(), 'moldy-messages-'))
    t.after(() => rm(cwd, { recursive: true, force: true }))
    await mkdir(path.join(cwd, 'messages'))
    for (const [locale, data] of Object.entries({ ko, en })) {
      if (data !== undefined) {
        const content = data === invalidJson ? '{' : JSON.stringify(data)
        await writeFile(path.join(cwd, 'messages', locale + '.json'), content)
      }
    }
    const result = spawnSync(process.execPath, [cli], { cwd, encoding: 'utf8' })
    assert.equal(result.status, error ? 1 : 0, result.stderr)
    if (error) assert.match(result.stderr, error)
  })
}
