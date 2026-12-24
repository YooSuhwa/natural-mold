import { describe, expect, it } from 'vitest'

import {
  consumeMainFrameRequestFailure,
  isReadOfReplacedDocument,
  observeAndRecordMainFrameRequestAtStart,
  type NextStaticChunkAbortInput,
  type RequestStartAccess,
} from '../e2e/helpers/next-static-chunk-abort'

const validAbort: NextStaticChunkAbortInput = {
  errorText: 'net::ERR_ABORTED',
  method: 'GET',
  resourceType: 'script',
  isMainFrame: true,
  startedBeforeCurrentMainFrameNavigation: true,
  requestUrl: 'http://localhost:3100/_next/static/chunks/app/page.js?cache=1',
  currentPageUrl: 'http://localhost:3100/agents/agent-1/conversations/conversation-1',
}

function mainFrameRequest(isNavigationRequest: boolean, mainFrame: object): RequestStartAccess {
  return {
    isNavigationRequest: () => isNavigationRequest,
    serviceWorker: () => null,
    frame: () => mainFrame,
  }
}

describe('Next static chunk abort provenance', () => {
  it('accepts a delayed previous-document chunk after a later reload and cleans up its identity', () => {
    const mainFrame = {}
    const requestGenerations = new WeakMap<RequestStartAccess, number>()
    let generation = 0
    const initialNavigation = mainFrameRequest(true, mainFrame)
    const oldChunk = mainFrameRequest(false, mainFrame)
    const reloadNavigation = mainFrameRequest(true, mainFrame)

    const initial = observeAndRecordMainFrameRequestAtStart(
      requestGenerations,
      initialNavigation,
      mainFrame,
      generation,
    )
    expect(initial).toEqual({ navigationGeneration: 1, mainFrameNavigationBegan: true })
    if (initial === undefined) return
    generation = initial.navigationGeneration
    const chunk = observeAndRecordMainFrameRequestAtStart(
      requestGenerations,
      oldChunk,
      mainFrame,
      generation,
    )
    expect(chunk).toEqual({ navigationGeneration: 1, mainFrameNavigationBegan: false })
    const reload = observeAndRecordMainFrameRequestAtStart(
      requestGenerations,
      reloadNavigation,
      mainFrame,
      generation,
    )
    expect(reload).toEqual({ navigationGeneration: 2, mainFrameNavigationBegan: true })
    if (reload === undefined) return
    generation = reload.navigationGeneration

    const provenance = consumeMainFrameRequestFailure(requestGenerations, oldChunk, generation)
    const actual = isReadOfReplacedDocument({ ...validAbort, ...provenance })

    expect(actual).toBe(true)
    expect(requestGenerations.has(oldChunk)).toBe(false)
  })

  it('rejects current-generation and equal-shaped unobserved identities', () => {
    const mainFrame = {}
    const requestGenerations = new WeakMap<RequestStartAccess, number>()
    const navigation = mainFrameRequest(true, mainFrame)
    const currentChunk = mainFrameRequest(false, mainFrame)
    const sameShapedUnobservedChunk = mainFrameRequest(false, mainFrame)
    const startedNavigation = observeAndRecordMainFrameRequestAtStart(
      requestGenerations,
      navigation,
      mainFrame,
      0,
    )
    expect(startedNavigation).toBeDefined()
    if (startedNavigation === undefined) return
    const generation = startedNavigation.navigationGeneration
    observeAndRecordMainFrameRequestAtStart(requestGenerations, currentChunk, mainFrame, generation)

    const current = consumeMainFrameRequestFailure(requestGenerations, currentChunk, generation)
    const unobserved = consumeMainFrameRequestFailure(
      requestGenerations,
      sameShapedUnobservedChunk,
      generation,
    )

    expect(isReadOfReplacedDocument({ ...validAbort, ...current })).toBe(false)
    expect(isReadOfReplacedDocument({ ...validAbort, ...unobserved })).toBe(false)
    expect(requestGenerations.has(currentChunk)).toBe(false)
  })

  it('does not change the map or generation when request-start access is unsafe', () => {
    const mainFrame = {}
    const requestGenerations = new WeakMap<RequestStartAccess, number>()
    const generation = 7
    let serviceWorkerFrameCalls = 0
    const serviceWorkerThrow: RequestStartAccess = {
      isNavigationRequest: () => true,
      serviceWorker: () => {
        throw new Error('service worker unavailable')
      },
      frame: () => mainFrame,
    }
    const serviceWorkerRequest: RequestStartAccess = {
      isNavigationRequest: () => true,
      serviceWorker: () => ({}),
      frame: () => {
        serviceWorkerFrameCalls += 1
        return mainFrame
      },
    }
    const frameThrow: RequestStartAccess = {
      isNavigationRequest: () => true,
      serviceWorker: () => null,
      frame: () => {
        throw new Error('frame unavailable')
      },
    }
    const navigationThrow: RequestStartAccess = {
      isNavigationRequest: () => {
        throw new Error('navigation unavailable')
      },
      serviceWorker: () => null,
      frame: () => mainFrame,
    }
    const iframeRequest: RequestStartAccess = {
      isNavigationRequest: () => true,
      serviceWorker: () => null,
      frame: () => ({}),
    }

    for (const request of [
      serviceWorkerThrow,
      serviceWorkerRequest,
      frameThrow,
      navigationThrow,
      iframeRequest,
    ]) {
      expect(
        observeAndRecordMainFrameRequestAtStart(requestGenerations, request, mainFrame, generation),
      ).toBeUndefined()
      expect(requestGenerations.has(request)).toBe(false)
    }

    expect(generation).toBe(7)
    expect(serviceWorkerFrameCalls).toBe(0)
  })

  it.each([
    ['a script', 'script', '/_next/static/chunks/app/page.js?cache=1'],
    ['a picture', 'image', '/_next/image?url=%2Fagent-fix-hero.webp&w=256&q=75'],
    ['a stylesheet', 'stylesheet', '/_next/static/chunks/app/page.css'],
    ['a font', 'font', '/_next/static/media/pretendard.woff2'],
  ])('accepts %s the replaced document was still reading', (_label, resourceType, path) => {
    const requestUrl = new URL(path, validAbort.currentPageUrl).href

    expect(isReadOfReplacedDocument({ ...validAbort, resourceType, requestUrl })).toBe(true)
  })

  it.each([
    ['a connection reset', { errorText: 'net::ERR_CONNECTION_RESET' }],
    ['a failed picture', { resourceType: 'image', errorText: 'net::ERR_FAILED' }],
    ['an abort with extra text', { errorText: 'net::ERR_ABORTED extra' }],
    ['a POST request', { method: 'POST' }],
    ['the document itself', { resourceType: 'document' }],
    ['an iframe request', { isMainFrame: false }],
    ['a current-navigation request', { startedBeforeCurrentMainFrameNavigation: false }],
    ['a cross-origin URL', { requestUrl: 'http://localhost:3200/_next/static/chunks/app/page.js' }],
    ['a malformed request URL', { requestUrl: 'not-a-url' }],
    ['a malformed page URL', { currentPageUrl: 'not-a-url' }],
  ])('rejects %s', (_label, overrides: Partial<NextStaticChunkAbortInput>) => {
    const input: NextStaticChunkAbortInput = { ...validAbort, ...overrides }

    const actual = isReadOfReplacedDocument(input)

    expect(actual).toBe(false)
  })
})
