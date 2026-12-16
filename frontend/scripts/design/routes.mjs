import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { readdirSync } from 'node:fs'
import { sep } from 'node:path'

function pagePaths(files, separator) {
  const pages = new Set()
  for (const file of files) {
    const parts = file.split(separator)
    if (!/^page\.[jt]sx?$/.test(parts.pop()) || parts.some((s) => s.startsWith('_'))) continue
    const url = parts.filter((s) => !/^\(.*\)$/.test(s) && !s.startsWith('@'))
    pages.add('/' + url.join('/'))
  }
  return pages
}

export function existingAtBase(root, base) {
  assert.match(base, /^[0-9a-f]{40}$/)
  const git = (...args) => execFileSync('git', args, { cwd: root, encoding: 'utf8' })
  const file = 'frontend/scripts/design/existing-routes.json'
  if (git('ls-tree', '--name-only', base, '--', file).trim())
    return JSON.parse(git('show', base + ':' + file))
  const source = git('ls-tree', '-r', '--name-only', '-z', base + ':frontend/src/app')
  return pagePaths(source.split('\0'), '/')
}

export function checkRoutes(app, existing, cases, previous = existing) {
  const pages = pagePaths(readdirSync(app, { recursive: true }), sep)
  const original = new Set(previous)
  for (const route of existing)
    assert(original.has(route), 'New routes require a browser case, not a legacy entry: ' + route)
  const covered = new Set()
  const stateNames = new Set()
  for (const { route, prepare, ready, states } of cases) {
    if (states !== undefined) {
      assert(Array.isArray(states) && states.length, 'Provide a browser state for ' + route)
      for (const state of states) {
        assert(typeof state === 'string' && state.trim(), 'Name the browser state for ' + route)
        assert(!stateNames.has(state), 'Duplicate browser state ' + state)
        stateNames.add(state)
      }
      continue
    }
    assert(typeof ready === 'string' && ready.trim(), 'Provide a ready selector for ' + route)
    assert(!route.includes('[') || typeof prepare === 'function', 'Provide a fixture for ' + route)
  }
  for (const route of [...existing, ...cases.map((c) => c.route)]) {
    assert(!covered.has(route), 'Duplicate design route ' + route)
    assert(pages.has(route), 'Remove stale design route ' + route)
    covered.add(route)
  }
  const missing = [...pages].filter((route) => !covered.has(route))
  assert(
    !missing.length,
    'Add browser cases to e2e/helpers/design-routes.ts for ' + missing.join(', '),
  )
  return pages.size
}
