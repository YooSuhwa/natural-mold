import type { Page } from '@playwright/test'

export type DesignRoute = {
  route: string
  ready: string
  prepare?: (page: Page) => Promise<string>
}

// The tested destination must be a concrete URL for the registered page.
export function designUrl(pattern: string, url: string) {
  const base = 'http://localhost'
  const target = new URL(url, base)
  const invalid = () => {
    throw new Error('Provide a local test URL for ' + pattern)
  }
  if (!url.startsWith('/') || url.startsWith('//') || target.origin !== base || url.includes('\\'))
    invalid()
  const segments = (path: string) => (path === '/' ? [] : path.slice(1).split('/'))
  const actual = segments(target.pathname).map(decodeURIComponent)
  if (actual.some((value) => !value || /[\[\]\\/]/.test(value))) invalid()
  const expected = segments(pattern)
  for (const [i, part] of expected.entries()) {
    if (part.startsWith('[[...')) return url
    if (part.startsWith('[...') && actual.length > i) return url
    if (!part.startsWith('[') && part !== actual[i]) invalid()
  }
  if (actual.length !== expected.length) invalid()
  return url
}

// Keep setup local to the test. Dynamic routes must return a real seeded URL.
export const designRoutes: readonly DesignRoute[] = [
  { route: '/skills', ready: '[data-empty-kind="first-use"], table tbody tr' },
  { route: '/approvals', ready: '[role="tabpanel"] > :is(p, ul)' },
  { route: '/settings/organization', ready: '#org-name' },
]
