import '@testing-library/jest-dom/vitest'
import { isCommonAssetRequest } from 'msw'
import { setupServer } from 'msw/node'
import { afterAll, afterEach, beforeAll, vi } from 'vitest'

import { handlers } from './mocks/handlers'

vi.mock('next/navigation', () => ({
  useRouter: () => ({
    push: vi.fn(),
    replace: vi.fn(),
    prefetch: vi.fn(),
    back: vi.fn(),
  }),
  usePathname: () => '/',
  useParams: () => ({}),
  useSearchParams: () => new URLSearchParams(),
}))

class ResizeObserverPolyfill {
  observe() {}
  unobserve() {}
  disconnect() {}
}
class IntersectionObserverPolyfill {
  observe() {}
  unobserve() {}
  disconnect() {}
  takeRecords() {
    return []
  }
}
class MemoryStorage implements Storage {
  private readonly items = new Map<string, string>()

  get length(): number {
    return this.items.size
  }

  clear(): void {
    this.items.clear()
  }

  getItem(key: string): string | null {
    return this.items.get(key) ?? null
  }

  key(index: number): string | null {
    return Array.from(this.items.keys())[index] ?? null
  }

  removeItem(key: string): void {
    this.items.delete(key)
  }

  setItem(key: string, value: string): void {
    this.items.set(key, value)
  }
}
globalThis.ResizeObserver ??= ResizeObserverPolyfill as unknown as typeof ResizeObserver
globalThis.IntersectionObserver ??=
  IntersectionObserverPolyfill as unknown as typeof IntersectionObserver

function hasStorageApi(value: unknown): value is Storage {
  return (
    typeof value === 'object' &&
    value !== null &&
    'getItem' in value &&
    'setItem' in value &&
    'removeItem' in value &&
    'clear' in value
  )
}

function ensureWindowStorage(key: 'localStorage' | 'sessionStorage'): void {
  if (hasStorageApi(window[key])) return
  Object.defineProperty(window, key, {
    configurable: true,
    value: new MemoryStorage(),
  })
}

if (typeof window !== 'undefined') {
  ensureWindowStorage('localStorage')
  ensureWindowStorage('sessionStorage')
  if (!window.matchMedia) {
    window.matchMedia = (query: string) =>
      ({
        matches: false,
        media: query,
        onchange: null,
        addListener: () => {},
        removeListener: () => {},
        addEventListener: () => {},
        removeEventListener: () => {},
        dispatchEvent: () => false,
      }) as MediaQueryList
  }
  if (!Element.prototype.scrollIntoView) {
    Element.prototype.scrollIntoView = () => {}
  }
  if (!Element.prototype.scrollTo) {
    Element.prototype.scrollTo = (() => {}) as Element['scrollTo']
  }
  if (!HTMLElement.prototype.hasPointerCapture) {
    HTMLElement.prototype.hasPointerCapture = () => false
  }
  if (!HTMLElement.prototype.setPointerCapture) {
    HTMLElement.prototype.setPointerCapture = () => {}
  }
  if (!HTMLElement.prototype.releasePointerCapture) {
    HTMLElement.prototype.releasePointerCapture = () => {}
  }
}

export const server = setupServer(...handlers)

const missingHandlers = new Set<string>()

function assertRequestsHandled() {
  const missing = [...missingHandlers]
  missingHandlers.clear()
  if (missing.length) throw new Error('Add an MSW handler for ' + missing.join(', '))
}

beforeAll(() =>
  server.listen({
    onUnhandledRequest(request, print) {
      if (isCommonAssetRequest(request)) return
      const url = new URL(request.url)
      missingHandlers.add(request.method + ' ' + url.pathname)
      print.error()
    },
  }),
)
afterEach(() => {
  server.resetHandlers()
  assertRequestsHandled()
})
afterAll(() => {
  server.close()
  assertRequestsHandled()
})
