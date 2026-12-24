import { spawnSync } from 'node:child_process'
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { check, divide, readTests } from './e2e-shard.mjs'

const script = path.join(path.dirname(fileURLToPath(import.meta.url)), 'e2e-shard.mjs')

function reportOf(files, results) {
  return {
    suites: files.map((file) => ({
      file,
      title: file,
      specs: [],
      suites: [{ title: 'group', specs: [{ file, title: 'works', tests: [{ results }] }] }],
    })),
  }
}

describe('divide', () => {
  it('gives every file to one shard and keeps the shards equally long', () => {
    const seconds = { a: 10, b: 20, c: 30, d: 40, e: 50, f: 60 }

    expect(divide(['a', 'a', 'b', 'c', 'd', 'e', 'f'], seconds, 3)).toEqual([
      ['a', 'f'],
      ['b', 'e'],
      ['c', 'd'],
    ])
  })

  it('counts files without a recorded time as usual ones', () => {
    const seconds = { long: 20, usual: 10, short: 5 }

    expect(divide(['long', 'new-1', 'new-2', 'short', 'usual'], seconds, 2)).toEqual([
      ['long', 'usual'],
      ['new-1', 'new-2', 'short'],
    ])
  })
})

describe('check', () => {
  const suite = readTests(reportOf(['a.spec.ts', 'folder/b.spec.ts', 'c.spec.ts'], []))
  const passed = [{ duration: 1500, status: 'passed' }]
  let directory
  let log

  function saveShard(number, files, results = passed) {
    const folder = path.join(directory, `shard-${number}`, 'output/captures/results')
    mkdirSync(folder, { recursive: true })
    writeFileSync(path.join(folder, 'execution.json'), JSON.stringify(reportOf(files, results)))
  }

  beforeEach(() => {
    directory = mkdtempSync(path.join(tmpdir(), 'e2e-shard-'))
    log = vi.spyOn(console, 'log').mockImplementation(() => {})
  })

  afterEach(() => {
    log.mockRestore()
    rmSync(directory, { force: true, recursive: true })
  })

  it('accepts shards that ran every test once, and saves the times of their files', () => {
    saveShard(1, ['folder/b.spec.ts'])
    saveShard(2, ['c.spec.ts', 'a.spec.ts'])

    expect(check(directory, suite)).toBe(true)
    expect(log).toHaveBeenLastCalledWith('3 tests ran, and scripted-full has 3.')
    const seconds = JSON.parse(readFileSync(path.join(directory, 'e2e-spec-seconds.json'), 'utf8'))
    expect(seconds).toEqual({
      'e2e/a.spec.ts': 1.5,
      'e2e/c.spec.ts': 1.5,
      'e2e/folder/b.spec.ts': 1.5,
    })
  })

  it.each([
    ['a file that no shard has', () => {}],
    ['a test that did not start', () => saveShard(2, ['folder/b.spec.ts'], [])],
  ])('refuses %s', (_, save) => {
    saveShard(1, ['a.spec.ts', 'c.spec.ts'])
    save()

    expect(check(directory, suite)).toBe(false)
    expect(log).toHaveBeenCalledWith('did not run: e2e/folder/b.spec.ts > group > works')
  })

  it('refuses a test that ran twice or that the suite does not have', () => {
    saveShard(1, ['a.spec.ts', 'folder/b.spec.ts'])
    saveShard(2, ['a.spec.ts', 'c.spec.ts', 'd.spec.ts'])

    expect(check(directory, suite)).toBe(false)
    expect(log).toHaveBeenCalledWith('ran twice: e2e/a.spec.ts > group > works')
    expect(log).toHaveBeenCalledWith('unknown: e2e/d.spec.ts > group > works')
  })
})

describe('the command', () => {
  const run = (...options) =>
    spawnSync(process.execPath, [script, ...options], { encoding: 'utf8' })

  it('fails for a shard without files, because an empty selection runs the whole suite', () => {
    const { status, stderr, stdout } = run('5/4')

    expect(stdout).toBe('')
    expect(stderr).toContain('There is no shard 5/4 of scripted-full.')
    expect(status).toBe(1)
  }, 60_000)

  it('fails when the shards left tests out, also those with "live" in the file name', () => {
    const directory = mkdtempSync(path.join(tmpdir(), 'e2e-shard-'))
    try {
      const { status, stdout } = run('--check', directory)

      expect(stdout).toContain('did not run: e2e/smoke.spec.ts > ')
      expect(stdout).toContain('did not run: e2e/chat-navigator-live.spec.ts > ')
      expect(stdout).toContain('0 tests ran, and scripted-full has ')
      expect(status).toBe(1)
    } finally {
      rmSync(directory, { recursive: true })
    }
  }, 60_000)
})
