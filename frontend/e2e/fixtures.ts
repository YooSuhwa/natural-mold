import { recordFailureUiEvidence } from './helpers/failure-ui-evidence'
import {
  test as base,
  expect,
  type Page,
  type APIRequestContext,
  type APIResponse,
  type Request,
} from '@playwright/test'

import {
  consumeMainFrameRequestFailure,
  isExpectedNextStaticChunkAbort,
  isSameOriginNextJavaScriptChunk,
  observeAndRecordMainFrameRequestAtStart,
} from './helpers/next-static-chunk-abort'
import {
  classifyRequestFailure,
  classifyResponseFailure,
  isExpectedNextRscPrefetchAbort,
  isExpectedApiReadNavigationAbort,
  deferredDocumentAbortCode,
  collectNetworkFailureCodes,
  createDocumentCommitTracker,
  shouldDeferApiReadAbort,
  recordNetworkFailure,
  type DeferredDocumentAbort,
  type DocumentReplacement,
  type NetworkFailureCode,
} from './helpers/network-failure-diagnostic'
import { ONBOARDING_DISMISSED_FLAG, SUPER_USER_WELCOMED_FLAG } from '../src/lib/auth/session-flags'
import { installCompletedAgUiResponseObserver } from './helpers/ag-ui-complete-response'
import { observeHistoryRecovery } from './helpers/history-recovery'
import { hasAcceptedAgUiFetch } from './helpers/ag-ui-stream-acceptance'
import { waitForAgentRunsBeforeDelete } from './helpers/agent-cleanup'
import { E2E_USER_NAME } from './user-name.mjs'

export { E2E_USER_NAME }

export async function dismissWelcomeDialogs(page: Page) {
  await page.addInitScript(
    ({ onboarding, welcome }) => {
      if (window.top !== window) return
      sessionStorage.setItem(onboarding, '1')
      sessionStorage.setItem(welcome, '1')
    },
    { onboarding: ONBOARDING_DISMISSED_FLAG, welcome: SUPER_USER_WELCOMED_FLAG },
  )
}

type ErrorCollector = {
  expectCompletedStream(request: Request): Promise<void>
  expectReadyForReload(conversationId: string): Promise<void>
  console: string[]
  page: string[]
  network: NetworkFailureCode[]
  pendingReadRecoveries(): number
  hasCompletedStream(request: Request): boolean
  confirmRestoredRun(request: Request, snapshot: unknown): boolean
  confirmFailedStream(threadId: string, runId: string, physicalRunId: string): boolean
  confirmStaleReattachment(threadId: string, runId: string, physicalRunId: string): boolean
}

const E2E_USER = {
  id: '00000000-0000-4000-8000-000000000001',
  email: process.env.E2E_USER_EMAIL ?? process.env.E2E_EMAIL ?? 'playwright-e2e@moldy.dev',
  name: E2E_USER_NAME,
  is_super_user: true,
  is_active: true,
  created_at: '2026-01-01T00:00:00.000Z',
  last_login_at: null,
}

export const BACKEND_PORT = process.env.E2E_BACKEND_PORT ?? '8001'
export const API_BASE = process.env.E2E_API_BASE_URL ?? `http://localhost:${BACKEND_PORT}`
export const E2E_EMAIL =
  process.env.E2E_USER_EMAIL ?? process.env.E2E_EMAIL ?? 'playwright-e2e@moldy.dev'
export const E2E_PASSWORD =
  process.env.E2E_USER_PASSWORD ?? process.env.E2E_PASSWORD ?? 'correct horse battery staple 42'

export type CsrfHeaders = Record<string, string>
type JsonResponse = Pick<APIResponse, 'ok' | 'status' | 'text' | 'json'>

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

export async function failWithBody(label: string, response: JsonResponse): Promise<never> {
  const body = await response.text().catch(() => '')
  throw new Error(`${label} failed (${response.status()}): ${body.slice(0, 800)}`)
}

export async function apiJson(response: JsonResponse, label: string): Promise<unknown> {
  if (!response.ok()) {
    await failWithBody(label, response)
  }
  const body: unknown = await response.json()
  return body
}

export async function apiGetJson(request: APIRequestContext, url: string): Promise<unknown> {
  return apiJson(await request.get(url), `GET ${url}`)
}

export async function apiPostJson(
  request: APIRequestContext,
  url: string,
  csrfHeaders: CsrfHeaders,
  data?: Record<string, unknown>,
): Promise<unknown> {
  return apiJson(await request.post(url, { headers: csrfHeaders, data }), `POST ${url}`)
}

export async function apiDeleteOk(
  request: APIRequestContext,
  url: string,
  csrfHeaders: CsrfHeaders,
): Promise<void> {
  if (/^\/api\/agents\/[^/]+$/.test(new URL(url).pathname)) {
    await waitForAgentRunsBeforeDelete(request, url)
  }
  const response = await request.delete(url, { headers: csrfHeaders })
  if (!response.ok() && response.status() !== 404) {
    await failWithBody(`DELETE ${url}`, response)
  }
}

export async function loginApi(request: APIRequestContext): Promise<CsrfHeaders> {
  const body = await apiJson(
    await request.post(`${API_BASE}/api/auth/login`, {
      data: { email: E2E_EMAIL, password: E2E_PASSWORD },
    }),
    'E2E API login',
  )
  if (!isRecord(body) || typeof body.csrf_token !== 'string') {
    throw new Error('E2E API login did not return a CSRF token')
  }
  return { 'X-CSRF-Token': body.csrf_token }
}

function isKnownBenignConsoleError(text: string): boolean {
  return (
    text.includes('favicon') ||
    text.includes('Download the React DevTools') ||
    text.includes('React DevTools') ||
    text.includes('Failed to load resource: the server responded with a status of 404')
  )
}

function isExpectedNonOkResponse(url: string): boolean {
  return url.includes('favicon')
}

export const test = base.extend<{ authMock: void; failureUi: void; errors: ErrorCollector }>({
  failureUi: [
    async ({ page }, use, testInfo) => {
      await use()
      if (testInfo.status === testInfo.expectedStatus || page.isClosed()) return
      await recordFailureUiEvidence(page, testInfo)
    },
    { auto: true },
  ],
  authMock: [
    async ({ page }, use) => {
      await dismissWelcomeDialogs(page)
      if (process.env.PW_SKIP_BACKEND === '1') {
        await page.route('**/api/auth/me', (route) => route.fulfill({ json: E2E_USER }))
      }
      await use()
    },
    { auto: true },
  ],
  errors: async ({ page }, provide, testInfo) => {
    const history = observeHistoryRecovery(API_BASE)
    const consoleErrors: { text: string; url: string }[] = []
    const successfulReads = new Map<string, number>()
    const requestRoutes = new WeakMap<Request, number>()
    let routeVersion = 0
    let pathname = new URL(page.url()).pathname
    const persistentNetworkCodes: NetworkFailureCode[] = []
    const deferredDocumentAborts: Array<DeferredDocumentAbort & { readonly url: string }> = []
    const completedResponses = await installCompletedAgUiResponseObserver(page, API_BASE)
    const restoredRuns = new WeakSet<Request>()
    const acceptedAgUiRuns = new WeakMap<Request, { physical: boolean }>()
    const navigations = new WeakMap<Request, DocumentReplacement>()
    const reloadRequests = new Map<Request, string>()
    const errors: ErrorCollector = {
      async expectReadyForReload(conversationId) {
        const path = '/api/conversations/' + conversationId
        await expect
          .poll(
            async () => {
              const detail = await apiGetJson(page.request, API_BASE + path)
              return isRecord(detail) ? detail.unread_count : null
            },
            { message: 'Expected the visible conversation to be marked read', timeout: 15_000 },
          )
          .toBe(0)
        await expect
          .poll(
            () =>
              [...reloadRequests.values()].filter(
                (key) =>
                  key === 'chunk' ||
                  key === path + '/read' ||
                  key === path + '/independent-jobs' ||
                  key === path + '/ag-ui/snapshot',
              ),
            {
              message: 'Expected chat scripts, read receipts, job lists and snapshots to finish before reload',
            },
          )
          .toEqual([])
      },
      async expectCompletedStream(request) {
        await expect
          .poll(() => completedResponses.hasCompleted(request), {
            message: 'Expected a complete AG-UI stream for the accepted request',
            timeout: 15_000,
          })
          .toBe(true)
      },
      get console() {
        return history.unexpectedConsoleErrors(consoleErrors)
      },
      page: [],
      pendingReadRecoveries: () =>
        deferredDocumentAborts.filter(
          (candidate) =>
            candidate.input.method === 'GET' &&
            candidate.completedInCurrentDocument &&
            !candidate.completedInCurrentDocument(),
        ).length,
      hasCompletedStream: (request) => completedResponses.hasCompleted(request),
      confirmRestoredRun(request, snapshot) {
        const start = requestRoutes.get(request)
        if (
          start === undefined ||
          routeVersion <= start ||
          !completedResponses.confirmRestoredRun(request, snapshot)
        )
          return false
        restoredRuns.add(request)
        return true
      },
      confirmFailedStream: (threadId, runId, physicalRunId) =>
        completedResponses.confirmFailedStream(threadId, runId, physicalRunId),
      confirmStaleReattachment: (threadId, runId, physicalRunId) =>
        completedResponses?.confirmStaleReattachment(threadId, runId, physicalRunId) ?? false,
      get network(): NetworkFailureCode[] {
        return collectNetworkFailureCodes(
          history.conflicts.some((item) => !item.requiresSnapshot || !item.restored)
            ? [...persistentNetworkCodes, 'api_response_failure']
            : persistentNetworkCodes,
          deferredDocumentAborts,
          documentCommits.generation,
        )
      },
    }
    const mainFrameRequestGenerations = new WeakMap<Request, number>()
    let mainFrameNavigationGeneration = 0
    const documentCommits = createDocumentCommitTracker()
    const requestDocumentGenerations = new WeakMap<Request, number>()

    page.on('request', (request) => {
      const observation = observeAndRecordMainFrameRequestAtStart(
        mainFrameRequestGenerations,
        request,
        page.mainFrame(),
        mainFrameNavigationGeneration,
      )
      if (observation === undefined) return
      if (
        request.method() === 'GET' &&
        request.resourceType() === 'script' &&
        isSameOriginNextJavaScriptChunk(request.url(), page.url())
      ) {
        reloadRequests.set(request, 'chunk')
      } else if (request.resourceType() === 'fetch') {
        const url = new URL(request.url())
        if (
          url.origin === new URL(API_BASE).origin &&
          ((request.method() === 'POST' && url.pathname.endsWith('/read')) ||
            (request.method() === 'GET' &&
              (url.pathname.endsWith('/ag-ui/snapshot') || url.pathname.endsWith('/independent-jobs'))))
        )
          reloadRequests.set(request, url.pathname)
      }
      mainFrameNavigationGeneration = observation.navigationGeneration
      requestDocumentGenerations.set(request, documentCommits.generation)
      requestRoutes.set(request, routeVersion)
      if (observation.mainFrameNavigationBegan)
        navigations.set(request, documentCommits.navigationRequested())
    })
    page.on('framenavigated', (frame) => {
      if (frame !== page.mainFrame()) return
      const nextPath = new URL(page.url()).pathname
      if (pathname !== nextPath) routeVersion++
      pathname = nextPath
      if (documentCommits.latestNavigation?.committed === false) {
        for (const abort of deferredDocumentAborts) abort.completedInCurrentDocument?.()
      }
      documentCommits.frameNavigated()
    })
    page.on('console', (msg) => {
      if (msg.type() === 'error') {
        const text = msg.text()
        if (!isKnownBenignConsoleError(text)) {
          consoleErrors.push({ text, url: msg.location().url })
        }
      }
    })
    page.on('pageerror', (err) => errors.page.push(err.message))
    page.on('response', (response) => {
      const request = response.request()
      if (
        requestDocumentGenerations.has(request) &&
        hasAcceptedAgUiFetch(request, response, API_BASE)
      ) {
        const physical = Boolean(new Headers(response.headers()).get('X-Moldy-Run-Id')?.trim())
        acceptedAgUiRuns.set(request, { physical })
      }
      const status = response.status()
      const url = response.url()
      if (
        requestDocumentGenerations.has(request) &&
        request.resourceType() === 'fetch' &&
        !response.fromServiceWorker()
      ) {
        if (request.method() === 'GET' && status >= 200 && status < 300)
          successfulReads.set(url, (successfulReads.get(url) ?? 0) + 1)
        if (history.observe(response)) return
      }
      if (status >= 400 && !isExpectedNonOkResponse(url)) {
        recordNetworkFailure(
          persistentNetworkCodes,
          testInfo.annotations,
          classifyResponseFailure({ requestUrl: url }),
        )
        testInfo.annotations.push({
          type: 'moldy.response-failure.v1',
          description: JSON.stringify({
            pathname: new URL(url).pathname.slice(0, 500),
            method: response.request().method(),
            status,
          }),
        })
      }
    })
    page.on('requestfinished', (req) => reloadRequests.delete(req))
    page.on('requestfailed', (req) => {
      reloadRequests.delete(req)
      const failedNavigation = navigations.get(req)
      if (failedNavigation) documentCommits.navigationFailed(failedNavigation)
      const requestStartNavigationGeneration = mainFrameRequestGenerations.get(req)
      const requestStartDocumentGeneration = requestDocumentGenerations.get(req)
      requestDocumentGenerations.delete(req)
      const nextStaticChunkProvenance = consumeMainFrameRequestFailure(
        mainFrameRequestGenerations,
        req,
        mainFrameNavigationGeneration,
      )
      const url = req.url()
      const errorText = req.failure()?.errorText ?? 'unknown'
      const acceptance = acceptedAgUiRuns.get(req)
      acceptedAgUiRuns.delete(req)
      const acceptedRunReplacement =
        acceptance &&
        errorText === 'net::ERR_ABORTED' &&
        nextStaticChunkProvenance.startedBeforeCurrentMainFrameNavigation
          ? documentCommits.latestNavigation
          : undefined
      let delivered = false
      const routeAtStart = requestRoutes.get(req)
      const readsAtAbort = successfulReads.get(url) ?? 0
      const canceledQuery =
        req.method() === 'GET' &&
        req.resourceType() === 'fetch' &&
        nextStaticChunkProvenance.isMainFrame &&
        errorText === 'net::ERR_ABORTED' &&
        new URL(url).origin === new URL(API_BASE).origin &&
        /^\/api\/conversations\/[^/]+\/(?:independent-jobs|child-tasks|team-messages|message-origins|working-document|inbox|steers|ag-ui\/(?:history-page|snapshot))$/.test(
          new URL(url).pathname,
        )
      const completedInCurrentDocument =
        canceledQuery && routeAtStart !== undefined
          ? () =>
              routeVersion > routeAtStart ||
              documentCommits.generation > (requestStartDocumentGeneration ?? Infinity) ||
              (successfulReads.get(url) ?? 0) > readsAtAbort
          : acceptance?.physical &&
              completedResponses &&
              errorText === 'net::ERR_ABORTED' &&
              nextStaticChunkProvenance.isMainFrame &&
              !nextStaticChunkProvenance.startedBeforeCurrentMainFrameNavigation &&
              requestStartDocumentGeneration === documentCommits.generation
            ? () => {
                if (requestStartDocumentGeneration === documentCommits.generation)
                  delivered = completedResponses.hasCompleted(req) || restoredRuns.has(req)
                return delivered
              }
            : undefined
      completedInCurrentDocument?.()
      const expectedRouteTransitionAbort =
        errorText.includes('net::ERR_ABORTED') &&
        req.method() === 'GET' &&
        (/\/api\/agents\/summary(?:\?.*)?$/.test(url) ||
          /\/api\/artifacts(?:\?.*)?$/.test(url) ||
          /\/api\/auth\/me$/.test(url) ||
          /\/api\/conversations\/page(?:\?.*)?$/.test(url) ||
          /\/api\/artifacts\/[^/]+\/content(?:\?.*)?$/.test(url) ||
          /\/api\/conversations\/[^/?]+(?:\?.*)?$/.test(url) ||
          /\/api\/conversations\/[^/]+\/artifacts(?:\?.*)?$/.test(url) ||
          /\/api\/conversations\/[^/]+\/files(?:\?.*)?$/.test(url) ||
          /\/api\/conversations\/[^/]+\/messages(?:\?.*)?$/.test(url) ||
          /\/api\/conversations\/[^/]+\/pinned-summary(?:\?.*)?$/.test(url) ||
          /\/api\/conversations\/[^/]+\/run-message-links(?:\?.*)?$/.test(url) ||
          /\/api\/conversations\/[^/]+\/run-inputs(?:\?.*)?$/.test(url) ||
          /\/api\/agents\/[^/]+(?:$|\/conversations(?:\/page)?(?:\?.*)?$)/.test(url))
      const expectedFollowupTransitionAbort =
        errorText.includes('net::ERR_ABORTED') &&
        req.method() === 'POST' &&
        /\/api\/conversations\/[^/]+\/followup-suggestion(?:\?.*)?$/.test(url)
      const expectedBranchSwitchAbort =
        errorText.includes('net::ERR_ABORTED') &&
        req.method() === 'POST' &&
        /\/api\/conversations\/[^/]+\/messages\/switch-branch(?:\?.*)?$/.test(url)
      const expectedConversationDeleteAbort =
        errorText.includes('net::ERR_ABORTED') &&
        req.method() === 'DELETE' &&
        /\/api\/conversations\/[^/?]+(?:\/share)?(?:\?.*)?$/.test(url)
      const expectedNextStaticChunkAbort = isExpectedNextStaticChunkAbort({
        errorText,
        method: req.method(),
        resourceType: req.resourceType(),
        ...nextStaticChunkProvenance,
        requestUrl: url,
        currentPageUrl: page.url(),
      })
      const expectedNextRscPrefetchAbort = isExpectedNextRscPrefetchAbort({
        errorText,
        method: req.method(),
        resourceType: req.resourceType(),
        requestUrl: url,
        currentPageUrl: page.url(),
      })
      const expectedApiReadNavigationAbort = isExpectedApiReadNavigationAbort(
        {
          errorText,
          method: req.method(),
          resourceType: req.resourceType(),
          ...nextStaticChunkProvenance,
          requestUrl: url,
          currentPageUrl: page.url(),
        },
        API_BASE,
      )
      const apiReadAbortCandidate =
        requestStartNavigationGeneration !== undefined &&
        shouldDeferApiReadAbort(
          {
            errorText,
            method: req.method(),
            resourceType: req.resourceType(),
            ...nextStaticChunkProvenance,
            requestUrl: url,
            currentPageUrl: page.url(),
          },
          API_BASE,
          expectedApiReadNavigationAbort ||
            expectedRouteTransitionAbort ||
            expectedFollowupTransitionAbort ||
            expectedBranchSwitchAbort ||
            expectedConversationDeleteAbort ||
            expectedNextStaticChunkAbort ||
            expectedNextRscPrefetchAbort,
        )
      if (
        !url.includes('favicon') &&
        !expectedRouteTransitionAbort &&
        !expectedFollowupTransitionAbort &&
        !expectedBranchSwitchAbort &&
        !expectedConversationDeleteAbort &&
        !expectedNextStaticChunkAbort &&
        !expectedNextRscPrefetchAbort &&
        !expectedApiReadNavigationAbort &&
        !apiReadAbortCandidate &&
        !acceptedRunReplacement &&
        !completedInCurrentDocument
      ) {
        recordNetworkFailure(
          persistentNetworkCodes,
          testInfo.annotations,
          classifyRequestFailure({
            errorText,
            method: req.method(),
            resourceType: req.resourceType(),
            ...nextStaticChunkProvenance,
            requestUrl: url,
            currentPageUrl: page.url(),
          }),
        )
        if (url.startsWith(`${API_BASE}/api/`)) {
          testInfo.annotations.push({
            type: 'moldy.api-request-failure.v1',
            description: JSON.stringify({
              pathname: new URL(url).pathname.slice(0, 500),
              method: req.method(),
              resourceType: req.resourceType(),
              errorText,
              ...nextStaticChunkProvenance,
            }),
          })
        }
      }
      if (apiReadAbortCandidate || acceptedRunReplacement || completedInCurrentDocument) {
        if (requestStartDocumentGeneration !== undefined) {
          deferredDocumentAborts.push({
            startNavigationGeneration: requestStartDocumentGeneration,
            replacement: acceptedRunReplacement,
            completedInCurrentDocument,
            url,
            input: {
              errorText,
              method: req.method(),
              resourceType: req.resourceType(),
              ...nextStaticChunkProvenance,
              startedBeforeCurrentMainFrameNavigation:
                nextStaticChunkProvenance.startedBeforeCurrentMainFrameNavigation,
              requestUrl: url,
              currentPageUrl: page.url(),
            },
          })
        }
      }
    })

    await provide(errors)

    for (const conflict of history.conflicts) {
      if (conflict.requiresSnapshot && conflict.restored) continue
      recordNetworkFailure(persistentNetworkCodes, testInfo.annotations, 'api_response_failure')
      testInfo.annotations.push({
        type: 'moldy.response-failure.v1',
        description: JSON.stringify({
          pathname: new URL(conflict.url).pathname,
          method: 'GET',
          status: 409,
        }),
      })
    }
    for (const candidate of deferredDocumentAborts) {
      const code = deferredDocumentAbortCode(candidate, documentCommits.generation)
      if (code !== undefined) {
        recordNetworkFailure(persistentNetworkCodes, testInfo.annotations, code)
        testInfo.annotations.push({
          type: 'moldy.api-request-failure.v1',
          description: JSON.stringify({
            pathname: new URL(candidate.url).pathname.slice(0, 500),
            method: candidate.input.method,
            resourceType: candidate.input.resourceType,
            errorText: candidate.input.errorText,
            isMainFrame: candidate.input.isMainFrame,
            startedBeforeCurrentMainFrameNavigation:
              candidate.input.startedBeforeCurrentMainFrameNavigation,
          }),
        })
      }
    }

    completedResponses?.dispose()

    expect(errors.page, 'JS exceptions detected').toEqual([])
  },
})

export { expect }
