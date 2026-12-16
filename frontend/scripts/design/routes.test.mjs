import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, expect, it } from 'vitest'
import { checkRoutes } from './routes.mjs'
import { designUrl } from '../../e2e/helpers/design-routes'

let app
function pages(...files) {
  app = mkdtempSync(join(tmpdir(), 'design-routes-'))
  for (const dir of files) {
    mkdirSync(join(app, dir), { recursive: true })
    writeFileSync(join(app, dir, 'page.tsx'), '')
  }
  return app
}
afterEach(() => {
  if (app) rmSync(app, { force: true, recursive: true })
  app = undefined
})

it('does not allow a new route to bypass the browser suite through legacy entries', () => {
  expect(() => checkRoutes(pages('', 'reports'), ['/', '/reports'], [], ['/'])).toThrow('/reports')
})

it('validates the destination even when the fixture navigates to another registered page', () => {
  const pattern = '/items/[id]'
  expect(designUrl(pattern, '/items/a-1?view=grid')).toBe('/items/a-1?view=grid')
  for (const url of [
    '/skills',
    '/items/[id]',
    '/items/',
    '/items/a/b',
    '/items/%5Bid%5D',
    '//host/items/1',
  ]) {
    expect(() => designUrl(pattern, url)).toThrow()
  }
  expect(designUrl('/items/[[...slug]]', '/items')).toBe('/items')
  expect(designUrl('/items/[...slug]', '/items/a/b')).toBe('/items/a/b')
  expect(() => designUrl('/items/[...slug]', '/items')).toThrow()
})

it('requires a loaded content selector for every new route', () => {
  const root = pages('reports')
  for (const ready of [undefined, '', '  ']) {
    expect(() => checkRoutes(root, [], [{ route: '/reports', ready }])).toThrow(/ready.*reports/)
  }
  expect(checkRoutes(root, [], [{ route: '/reports', ready: 'table' }])).toBe(1)
})

it('rejects an unregistered new page and lists its path', () => {
  expect(() => checkRoutes(pages('', '(tools)/reports'), ['/'], [])).toThrow('/reports')
})

it('rejects a deleted page still registered for browser checks', () => {
  expect(() => checkRoutes(pages(''), ['/'], [{ route: '/retired', ready: 'table' }])).toThrow(
    '/retired',
  )
})

it('prevents a checked route from also appearing in the legacy list', () => {
  expect(() =>
    checkRoutes(pages('skills'), ['/skills'], [{ route: '/skills', ready: 'table' }]),
  ).toThrow('/skills')
})

it('requires dynamic paths to resolve a concrete test fixture', () => {
  expect(() =>
    checkRoutes(pages('items/[id]'), [], [{ route: '/items/[id]', ready: 'article' }]),
  ).toThrow('/items/[id]')
})

it('handles grouped pages and ignores private implementation folders', () => {
  const routes = [{ route: '/items/[id]', ready: 'article', prepare: async () => '/items/example' }]
  expect(checkRoutes(pages('', '(tools)/items/[id]', '_internal/example'), ['/'], routes)).toBe(2)
})

it('requires named, distinct browser states on pages with interactive fixtures', () => {
  const root = pages('tools', 'items/[id]')
  const detail = { route: '/items/[id]', states: ['Preview error'] }
  const check = (states) => checkRoutes(root, [], [detail, { route: '/tools', states }])
  for (const states of [[], ['  '], 'Open', ['Open', 'Open'], ['Preview error']]) {
    expect(() => check(states)).toThrow(/state/)
  }
  expect(check(['Open', 'Empty'])).toBe(2)
})
