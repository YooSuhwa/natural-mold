import { recordFailureUiEvidence } from './helpers/failure-ui-evidence'
import {
  test as base,
  expect,
  type APIRequestContext,
  type APIResponse,
  type Request,
} from '@playwright/test'

import {
  consumeMainFrameRequestFailure,
  isExpectedNextStaticChunkAbort,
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
import { hasAcceptedAgUiFetch } from './helpers/ag-ui-stream-acceptance'
import { waitForAgentRunsBeforeDelete } from './helpers/agent-cleanup'

type ErrorCollector = {
  console: string[]
  page: string[]
  network: NetworkFailureCode[]
  confirmStaleReattachment(threadId: string, runId: string, physicalRunId: string): boolean
}

const E2E_USER = {
  id: '00000000-0000-4000-8000-000000000001',
  email: process.env.E2E_USER_EMAIL ?? process.env.E2E_EMAIL ?? 'playwright-e2e@moldy.dev',
  name: process.env.E2E_USER_NAME ?? process.env.E2E_NAME ?? 'E2E User',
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
// Browser responses and APIRequestContext responses share this read-only contract.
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

function isExpectedNonOkResponse(url: string, status: number): boolean {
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
      // Resource journeys start after onboarding. Fresh throwaway users must
      // not open a modal over their settings, regardless of the host timezone.
      await page.addInitScript(
        ({ onboarding, welcome }) => {
          if (window.top !== window) return
          sessionStorage.setItem(onboarding, '1')
          sessionStorage.setItem(welcome, '1')
        },
        { onboarding: ONBOARDING_DISMISSED_FLAG, welcome: SUPER_USER_WELCOMED_FLAG },
      )
      if (process.env.PW_SKIP_BACKEND === '1') {
        await page.route('**/api/auth/me', (route) => route.fulfill({ json: E2E_USER }))
      }
      await use()
    },
    { auto: true },
  ],
  errors: async ({ page }, use, testInfo) => {
    const persistentNetworkCodes: NetworkFailureCode[] = []
    const deferredDocumentAborts: Array<DeferredDocumentAbort & { readonly url: string }> = []
    const completedResponses =
      process.env.NEXT_PUBLIC_CHAT_RUNTIME === 'ag_ui'
        ? await installCompletedAgUiResponseObserver(page, API_BASE)
        : null
    const acceptedAgUiRuns = new WeakMap<Request, { physical: boolean }>()
    const navigations = new WeakMap<Request, DocumentReplacement>()
    const errors: ErrorCollector = {
      console: [],
      page: [],
      confirmStaleReattachment: (threadId, runId, physicalRunId) =>
        completedResponses?.confirmStaleReattachment(threadId, runId, physicalRunId) ?? false,
      get network(): NetworkFailureCode[] {
        return collectNetworkFailureCodes(
          persistentNetworkCodes,
          deferredDocumentAborts,
          documentCommits.generation,
        )
      },
    }
    const mainFrameRequestGenerations = new WeakMap<Request, number>()
    let mainFrameNavigationGeneration = 0
    // Classify deferred disconnects only after the replacement document commits.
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
      mainFrameNavigationGeneration = observation.navigationGeneration
      requestDocumentGenerations.set(request, documentCommits.generation)
      if (observation.mainFrameNavigationBegan)
        navigations.set(request, documentCommits.navigationRequested())
    })
    page.on('framenavigated', (frame) => {
      if (frame !== page.mainFrame()) return
      if (documentCommits.latestNavigation?.committed === false) {
        for (const abort of deferredDocumentAborts) abort.completedInCurrentDocument?.()
      }
      documentCommits.frameNavigated()
    })
    page.on('console', (msg) => {
      if (msg.type() === 'error') {
        const text = msg.text()
        if (!isKnownBenignConsoleError(text)) {
          errors.console.push(text)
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
      if (status >= 400 && !isExpectedNonOkResponse(url, status)) {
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
    page.on('requestfailed', (req) => {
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
      // A POST that received a matching durable receipt can outlive the page that
      // opened it. Bind this abort to the specific replacement already underway.
      const acceptance = acceptedAgUiRuns.get(req)
      acceptedAgUiRuns.delete(req)
      const acceptedRunReplacement =
        acceptance &&
        errorText === 'net::ERR_ABORTED' &&
        nextStaticChunkProvenance.startedBeforeCurrentMainFrameNavigation
          ? documentCommits.latestNavigation
          : undefined
      // Chromium can report an aborted fetch after the app has already read the
      // terminal frame and EOF. Keep the failure until that exact response proves both.
      let delivered = false
      const completedInCurrentDocument =
        acceptance?.physical &&
        completedResponses &&
        errorText === 'net::ERR_ABORTED' &&
        nextStaticChunkProvenance.isMainFrame &&
        !nextStaticChunkProvenance.startedBeforeCurrentMainFrameNavigation &&
        requestStartDocumentGeneration === documentCommits.generation
          ? () => {
              if (requestStartDocumentGeneration === documentCommits.generation)
                delivered = completedResponses.hasCompleted(req)
              return delivered
            }
          : undefined
      completedInCurrentDocument?.()
      const expectedStreamDetach =
        errorText.includes('net::ERR_ABORTED') &&
        /\/api\/conversations\/[^/]+\/(messages|messages\/resume|runs\/[^/]+\/stream(?:\?.*)?|langgraph\/threads\/[^/]+\/stream\/events)$/.test(
          url,
        )
      const expectedSdkCancelAbort =
        errorText.includes('net::ERR_ABORTED') &&
        req.method() === 'POST' &&
        /\/threads\/[^/]+\/runs\/[^/]+\/cancel(?:\?.*)?$/.test(url)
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
          /\/api\/conversations\/[^/]+\/langgraph\/threads\/[^/]+\/state(?:\?.*)?$/.test(url) ||
          /\/api\/agents\/[^/]+(?:$|\/conversations(?:\/page)?(?:\?.*)?$)/.test(url))
      // Follow-up generation is an auxiliary request started after a completed
      // turn. An explicit page reload can cancel it before navigation finishes.
      // Only suppress the browser transport abort; HTTP failures are still
      // captured by the response listener above.
      const expectedFollowupTransitionAbort =
        errorText.includes('net::ERR_ABORTED') &&
        req.method() === 'POST' &&
        /\/api\/conversations\/[^/]+\/followup-suggestion(?:\?.*)?$/.test(url)
      const expectedLangGraphSdkTransitionAbort =
        errorText.includes('net::ERR_ABORTED') &&
        req.method() === 'POST' &&
        (/\/threads\/[^/]+\/history(?:\?.*)?$/.test(url) ||
          /\/api\/conversations\/[^/]+\/langgraph\/threads\/[^/]+\/commands(?:\?.*)?$/.test(url))
      const expectedBranchSwitchAbort =
        errorText.includes('net::ERR_ABORTED') &&
        req.method() === 'POST' &&
        /\/api\/conversations\/[^/]+\/messages\/switch-branch(?:\?.*)?$/.test(url)
      // Owner DELETE on a conversation-scoped resource (deleting the conversation,
      // or revoking its share link): the server completes the DELETE (confirmed by
      // a follow-up GET that returns 404), but the in-flight client request is
      // observed to abort around completion — a benign transport artifact,
      // mirroring the GET route-transition aborts. The functional outcome is still
      // asserted server-side via the 404 poll, so this only suppresses the
      // transport-level ERR_ABORTED, never a real 4xx/5xx (those surface via the
      // response handler above).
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
            expectedStreamDetach ||
            expectedSdkCancelAbort ||
            expectedRouteTransitionAbort ||
            expectedFollowupTransitionAbort ||
            expectedLangGraphSdkTransitionAbort ||
            expectedBranchSwitchAbort ||
            expectedConversationDeleteAbort ||
            expectedNextStaticChunkAbort ||
            expectedNextRscPrefetchAbort,
        )
      if (
        !url.includes('favicon') &&
        !expectedStreamDetach &&
        !expectedSdkCancelAbort &&
        !expectedRouteTransitionAbort &&
        !expectedFollowupTransitionAbort &&
        !expectedLangGraphSdkTransitionAbort &&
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

    await use(errors)

    // Finalize deferred candidates after all request/navigation events have
    // arrived. A later main-frame navigation proves prior-document provenance;
    // otherwise retain the real abort code.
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

    // Auto-verify: no JS exceptions after each test
    expect(errors.page, 'JS exceptions detected').toEqual([])
  },
})

export { expect }
