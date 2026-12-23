import { describe, expect, it } from 'vitest'
import {
  collectNetworkFailureCodes,
  createDocumentCommitTracker,
  deferredDocumentAbortCode,
  isCanceledApiRead,
  type DeferredDocumentAbort,
  type RequestFailureDiagnosticInput,
} from '../../e2e/helpers/network-failure-diagnostic'

const API = 'http://localhost:8101'
const CONVERSATION = `${API}/api/conversations/55ce328b-e4c5-49c2-a453-231e0b904b6b`
const input: RequestFailureDiagnosticInput = {
  requestUrl: `${API}/api/marketplace/versions/6e9a1380-40f1-4233-96db-ab7840b15af8`,
  currentPageUrl: 'http://localhost:3100/settings/marketplace-admin',
  method: 'GET',
  resourceType: 'fetch',
  errorText: 'net::ERR_ABORTED',
  isMainFrame: true,
  startedBeforeCurrentMainFrameNavigation: true,
}

describe('canceled API read', () => {
  it.each<Partial<RequestFailureDiagnosticInput>>([
    {},
    { startedBeforeCurrentMainFrameNavigation: false },
    { isMainFrame: false },
    { resourceType: 'xhr' },
    { requestUrl: `${API}/api/agents?offset=0` },
    { requestUrl: `${CONVERSATION}/runs/ec965b82-294b-4ed6-a2fe-15e0a30f6edb` },
  ])('is no failure, whatever canceled it: %j', (changed) => {
    expect(isCanceledApiRead({ ...input, ...changed }, API)).toBe(true)
  })

  it.each<Partial<RequestFailureDiagnosticInput>>([
    { method: 'POST' },
    { method: 'DELETE' },
    { errorText: 'net::ERR_FAILED' },
    { errorText: 'net::ERR_CONNECTION_RESET' },
    { errorText: 'net::ERR_ABORTED extra' },
    { requestUrl: input.requestUrl.replace('8101', '8201') },
    { requestUrl: `${API}/marketplace/items` },
    { requestUrl: `${API}/api` },
    { requestUrl: `${API}/apis/skills` },
    { requestUrl: 'not-a-url' },
  ])('does not cover any other failure: %j', (changed) => {
    expect(isCanceledApiRead({ ...input, ...changed }, API)).toBe(false)
  })
})

function runCommand(startNavigationGeneration: number): DeferredDocumentAbort {
  return {
    startNavigationGeneration,
    input: {
      ...input,
      requestUrl: `${CONVERSATION}/ag-ui/runs`,
      method: 'POST',
      startedBeforeCurrentMainFrameNavigation: false,
    },
  }
}

describe('event-order provenance correction', () => {
  const deferred = runCommand(4)

  it('reports before navigation and clears only after a later navigation', () => {
    expect(deferredDocumentAbortCode(deferred, 4)).toBe('api_request_abort')
    expect(deferredDocumentAbortCode(deferred, 5)).toBeUndefined()
  })

  it('retains the candidate when no later navigation occurs', () => {
    expect(collectNetworkFailureCodes([], [deferred], 4)).toEqual(['api_request_abort'])
  })

  it('keeps a current-document candidate alongside a cleared prior candidate', () => {
    expect(collectNetworkFailureCodes([], [deferred, runCommand(5)], 5)).toEqual([
      'api_request_abort',
    ])
  })

  it('retains unrelated request and response failures while clearing the candidate', () => {
    expect(
      collectNetworkFailureCodes(['api_request_abort', 'api_response_failure'], [deferred], 5),
    ).toEqual(['api_request_abort', 'api_response_failure'])
  })

  it('retains all codes when a current abort and response failure coexist', () => {
    expect(collectNetworkFailureCodes(['api_response_failure'], [runCommand(5)], 5)).toEqual([
      'api_request_abort',
      'api_response_failure',
    ])
  })
})

describe('outgoing-document command during a reload', () => {
  it('excuses a command the old page started after the reload request but before the commit', () => {
    const commits = createDocumentCommitTracker()
    commits.navigationRequested()
    const raced = runCommand(commits.generation)
    expect(deferredDocumentAbortCode(raced, commits.generation)).toBe('api_request_abort')
    commits.frameNavigated()
    expect(deferredDocumentAbortCode(raced, commits.generation)).toBeUndefined()
  })

  it('keeps an abort of the current document when no new document commits', () => {
    const commits = createDocumentCommitTracker()
    commits.navigationRequested()
    commits.frameNavigated()
    const current = runCommand(commits.generation)
    expect(collectNetworkFailureCodes([], [current], commits.generation)).toEqual([
      'api_request_abort',
    ])
  })

  it('does not treat a same-document history navigation as a new document', () => {
    const commits = createDocumentCommitTracker()
    const command = runCommand(commits.generation)
    commits.frameNavigated()
    expect(deferredDocumentAbortCode(command, commits.generation)).toBe('api_request_abort')
  })
})
