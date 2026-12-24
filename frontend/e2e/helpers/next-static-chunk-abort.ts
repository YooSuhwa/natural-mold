export type NextStaticChunkAbortInput = {
  readonly errorText: string
  readonly method: string
  readonly resourceType: string
  readonly isMainFrame: boolean
  readonly startedBeforeCurrentMainFrameNavigation: boolean
  readonly requestUrl: string
  readonly currentPageUrl: string
}

export type RequestStartAccess = {
  readonly isNavigationRequest: () => boolean
  readonly serviceWorker: () => unknown
  readonly frame: () => unknown
}

export type MainFrameRequestStart = {
  readonly navigationGeneration: number
  readonly mainFrameNavigationBegan: boolean
}

export type MainFrameRequestFailure = {
  readonly isMainFrame: boolean
  readonly startedBeforeCurrentMainFrameNavigation: boolean
}

const NEXT_STATIC_CHUNKS_PREFIX = '/_next/static/chunks/'

export function observeAndRecordMainFrameRequestAtStart<
  TRequest extends RequestStartAccess & object,
>(
  requestGenerations: WeakMap<TRequest, number>,
  request: TRequest,
  mainFrame: unknown,
  currentNavigationGeneration: number,
): MainFrameRequestStart | undefined {
  try {
    if (request.serviceWorker() !== null || request.frame() !== mainFrame) return undefined
    const mainFrameNavigationBegan = request.isNavigationRequest()
    let navigationGeneration = currentNavigationGeneration
    if (mainFrameNavigationBegan) navigationGeneration += 1
    requestGenerations.set(request, navigationGeneration)
    return { navigationGeneration, mainFrameNavigationBegan }
  } catch {
    return undefined
  }
}

export function consumeMainFrameRequestFailure<TRequest extends object>(
  requestGenerations: WeakMap<TRequest, number>,
  request: TRequest,
  currentNavigationGeneration: number,
): MainFrameRequestFailure {
  const requestGeneration = requestGenerations.get(request)
  requestGenerations.delete(request)
  return {
    isMainFrame: requestGeneration !== undefined,
    startedBeforeCurrentMainFrameNavigation:
      requestGeneration !== undefined && requestGeneration < currentNavigationGeneration,
  }
}

export function isSameOriginNextJavaScriptChunk(
  requestUrl: string,
  currentPageUrl: string,
): boolean {
  try {
    const request = new URL(requestUrl)
    const currentPage = new URL(currentPageUrl)
    return (
      request.origin === currentPage.origin &&
      request.pathname.startsWith(NEXT_STATIC_CHUNKS_PREFIX) &&
      request.pathname.endsWith('.js')
    )
  } catch {
    return false
  }
}

export function isNextStaticChunkRequestAbort(
  input: Pick<
    NextStaticChunkAbortInput,
    'errorText' | 'method' | 'resourceType' | 'requestUrl' | 'currentPageUrl'
  >,
): boolean {
  return (
    input.errorText === 'net::ERR_ABORTED' &&
    input.method === 'GET' &&
    input.resourceType === 'script' &&
    isSameOriginNextJavaScriptChunk(input.requestUrl, input.currentPageUrl)
  )
}

export function isReadOfReplacedDocument(input: NextStaticChunkAbortInput): boolean {
  if (
    input.errorText !== 'net::ERR_ABORTED' ||
    input.method !== 'GET' ||
    input.resourceType === 'document' ||
    !input.isMainFrame ||
    !input.startedBeforeCurrentMainFrameNavigation
  ) {
    return false
  }
  try {
    return new URL(input.requestUrl).origin === new URL(input.currentPageUrl).origin
  } catch {
    return false
  }
}
