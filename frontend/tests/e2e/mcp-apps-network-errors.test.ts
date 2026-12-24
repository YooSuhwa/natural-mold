import { describe, expect, it } from 'vitest'

import {
  KNOWN_SHIM_BEACON_URL,
  unexpectedMcpAppsBrowserErrors,
  type ConsoleErrorObservation,
  type RequestFailureObservation,
} from '../../e2e/helpers/mcp-apps-network-errors'

const APP_ORIGIN = 'http://localhost:3100'
const API = 'http://localhost:8101'
const knownConsoleError: ConsoleErrorObservation = {
  text: 'Failed to load resource: net::ERR_NAME_NOT_RESOLVED',
  locationUrl: KNOWN_SHIM_BEACON_URL,
}
const knownRequestFailure: RequestFailureObservation = {
  url: KNOWN_SHIM_BEACON_URL,
  errorText: 'net::ERR_NAME_NOT_RESOLVED',
  method: 'GET',
  resourceType: 'script',
  frameUrl: `https://fixture.scf.auiusercontent.com/hash/shim.html?origin=${APP_ORIGIN}`,
}

describe('MCP Apps optional shim telemetry classifier', () => {
  it('accepts a healthy run with no browser errors', () => {
    expect(unexpectedMcpAppsBrowserErrors([], [], APP_ORIGIN, API)).toEqual({
      consoleErrors: [],
      requestFailures: [],
    })
  })

  it('accepts only the exact known optional beacon failure', () => {
    expect(
      unexpectedMcpAppsBrowserErrors([knownConsoleError], [knownRequestFailure], APP_ORIGIN, API),
    ).toEqual({ consoleErrors: [], requestFailures: [] })
  })

  it('accepts the beacon after Cloudflare rotates its version segment', () => {
    const rotated =
      'https://static.cloudflareinsights.com/beacon.min.js/vce701823e78c4301a35b7e07294d87301792088814092'
    expect(
      unexpectedMcpAppsBrowserErrors(
        [{ ...knownConsoleError, locationUrl: rotated }],
        [{ ...knownRequestFailure, url: rotated }],
        APP_ORIGIN,
        API,
      ),
    ).toEqual({ consoleErrors: [], requestFailures: [] })
  })

  it('rejects other scripts on the beacon host', () => {
    const other = { ...knownRequestFailure, url: 'https://static.cloudflareinsights.com/other.js' }
    expect(unexpectedMcpAppsBrowserErrors([], [other], APP_ORIGIN, API).requestFailures).toEqual([
      other,
    ])
  })

  it('rejects an unrelated DNS failure even when the aggregate category is identical', () => {
    const unrelated = {
      ...knownRequestFailure,
      url: 'https://unrelated.invalid/beacon.js',
    }
    expect(
      unexpectedMcpAppsBrowserErrors([], [unrelated], APP_ORIGIN, API).requestFailures,
    ).toEqual([unrelated])
  })

  it('accepts canceled same-origin Next.js RSC prefetches from the app frame', () => {
    const prefetch: RequestFailureObservation = {
      url: `${APP_ORIGIN}/marketplace?_rsc=fixture`,
      errorText: 'net::ERR_ABORTED',
      method: 'GET',
      resourceType: 'fetch',
      frameUrl: `${APP_ORIGIN}/agents/agent-1/conversations/conversation-1`,
    }

    expect(unexpectedMcpAppsBrowserErrors([], [prefetch], APP_ORIGIN, API).requestFailures).toEqual(
      [],
    )
  })

  it('accepts only a canceled read of our API from the app frame', () => {
    const read: RequestFailureObservation = {
      url: `${API}/api/conversations/conversation-1/run-message-links?message_id=message-1`,
      errorText: 'net::ERR_ABORTED',
      method: 'GET',
      resourceType: 'fetch',
      frameUrl: `${APP_ORIGIN}/agents/agent-1/conversations/conversation-1`,
    }
    expect(unexpectedMcpAppsBrowserErrors([], [read], APP_ORIGIN, API).requestFailures).toEqual([])

    for (const changed of [
      { method: 'POST' },
      { errorText: 'net::ERR_FAILED' },
      { errorText: null },
      { url: 'https://unrelated.invalid/api/conversations' },
    ]) {
      const failure = { ...read, ...changed }
      expect(
        unexpectedMcpAppsBrowserErrors([], [failure], APP_ORIGIN, API).requestFailures,
      ).toEqual([failure])
    }
  })

  it.each(['ping', 'xhr'])(
    'accepts an aborted %s telemetry POST from the official shim',
    (resourceType) => {
      const frameOrigin = 'https://fixture.scf.auiusercontent.com'
      const telemetry: RequestFailureObservation = {
        url: `${frameOrigin}/cdn-cgi/rum?`,
        errorText: 'net::ERR_ABORTED',
        method: 'POST',
        resourceType,
        frameUrl: `${frameOrigin}/moldy-mcp-app/shim.html?origin=${APP_ORIGIN}`,
      }
      expect(
        unexpectedMcpAppsBrowserErrors([], [telemetry], APP_ORIGIN, API).requestFailures,
      ).toEqual([])
      for (const changed of [
        { url: `${APP_ORIGIN}/api/conversations` },
        { url: 'https://other.scf.auiusercontent.com/cdn-cgi/rum' },
        { errorText: 'net::ERR_CONNECTION_REFUSED' },
        { method: 'GET' },
        { resourceType: 'fetch' },
        { frameUrl: `${frameOrigin}/shim.html?origin=https://unrelated.invalid` },
      ]) {
        const unrelated = { ...telemetry, ...changed }
        expect(
          unexpectedMcpAppsBrowserErrors([], [unrelated], APP_ORIGIN, API).requestFailures,
        ).toEqual([unrelated])
      }
    },
  )
})
