import { act, renderHook } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '@/lib/api/errors'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { useMcpAppCallConnection } from '../call-connection'
import { createMcpAppsScopedFetch } from '../scoped-fetch'

const RUN_ID = '4dc6b0a0-8c0c-4eca-86be-758ba73a8a54'
const ROUTE_TOKEN = `moldy-mcp-app-v1:${RUN_ID}:call-route-1`

describe('MCP Apps scoped RemoteHost fetch', () => {
  it('routes a widget tool call through the immutable invocation endpoint', async () => {
    const invoke = vi.fn().mockResolvedValue({ structuredContent: { ok: true } })
    const scopedFetch = createMcpAppsScopedFetch('conversation-1', invoke)

    const response = await scopedFetch('/ignored-thread-wide-host', {
      method: 'POST',
      body: JSON.stringify({
        method: 'tools/call',
        params: { name: 'zoom_route', arguments: { level: 2 }, serverId: ROUTE_TOKEN },
      }),
    })

    expect(invoke).toHaveBeenCalledWith(
      `/api/conversations/conversation-1/runs/${RUN_ID}/mcp-apps/call-route-1`,
      {
        method: 'POST',
        body: JSON.stringify({
          method: 'tools/call',
          params: { name: 'zoom_route', arguments: { level: 2 } },
        }),
      },
    )
    expect(await response.json()).toEqual({ structuredContent: { ok: true } })
  })

  it('rejects a forged routing token without touching the backend', async () => {
    const invoke = vi.fn()
    const scopedFetch = createMcpAppsScopedFetch('conversation-1', invoke)

    const request = scopedFetch('/ignored', {
      method: 'POST',
      body: JSON.stringify({
        method: 'resources/read',
        params: { uri: 'ui://maps/route.html', serverId: 'server-chosen-by-widget' },
      }),
    })

    await expect(request).rejects.toThrow('Invalid MCP App invocation context')
    expect(invoke).not.toHaveBeenCalled()
  })

  it.each([
    ['stale', Object.assign(new Error('MCP App context is stale'), { status: 409 })],
    ['denied', Object.assign(new Error('MCP App tool is forbidden'), { status: 403 })],
  ])('propagates a backend %s decision to the renderer fallback', async (_label, error) => {
    const invoke = vi.fn().mockRejectedValue(error)
    const scopedFetch = createMcpAppsScopedFetch('conversation-1', invoke)

    const request = scopedFetch('/ignored', {
      method: 'POST',
      body: JSON.stringify({
        method: 'resources/list',
        params: { serverId: ROUTE_TOKEN },
      }),
    })

    await expect(request).rejects.toBe(error)
    expect(invoke).toHaveBeenCalledTimes(1)
  })

  it('injects a restrictive CSP ahead of a valid MCP App document', async () => {
    const invoke = vi.fn().mockResolvedValue({
      uri: 'ui://maps/route.html',
      mimeType: 'text/html;profile=mcp-app',
      html: '<html><head></head><body>route</body></html>',
      meta: {
        csp: {
          connectDomains: [
            'https://tiles.example.com',
            'http://insecure.example.com',
            'https://user:password@credential.example.com',
          ],
        },
      },
    })
    const scopedFetch = createMcpAppsScopedFetch('conversation-1', invoke)

    const response = await scopedFetch('/ignored', {
      method: 'POST',
      body: JSON.stringify({
        method: 'mcp-apps/read-resource',
        params: { uri: 'ui://maps/route.html', serverId: ROUTE_TOKEN },
      }),
    })

    const payload = await response.json()
    expect(payload.html).toMatch(/^<meta http-equiv="Content-Security-Policy"/)
    expect(payload.html).toContain("default-src 'none'")
    expect(payload.html).toContain('connect-src https://tiles.example.com')
    expect(payload.html).not.toContain('insecure.example.com')
    expect(payload.html).not.toContain('credential.example.com')
  })

  it('hands every refusal of a widget call to its card as a new list, even an identical one (C17)', async () => {
    const refusal = () =>
      new ApiError(409, 'credential_binding_required', 'Connect first', {
        connection: { requirements: [wireRequirement()] },
      })
    const invoke = vi.fn()
    const scopedFetch = createMcpAppsScopedFetch('conversation-c17', invoke)
    const call = () =>
      scopedFetch('/ignored-thread-wide-host', {
        method: 'POST',
        body: JSON.stringify({
          method: 'tools/call',
          params: { name: 'zoom_route', arguments: {}, serverId: ROUTE_TOKEN },
        }),
      })
    const { result } = renderHook(() =>
      useMcpAppCallConnection('conversation-c17', { runId: RUN_ID, toolCallId: 'call-route-1' }),
    )

    invoke.mockRejectedValueOnce(refusal())
    await act(() => expect(call()).rejects.toBeInstanceOf(ApiError))
    const first = result.current
    expect(first).toHaveLength(1)

    invoke.mockRejectedValueOnce(refusal())
    await act(() => expect(call()).rejects.toBeInstanceOf(ApiError))
    expect(result.current).toEqual(first)
    expect(result.current).not.toBe(first)

    invoke.mockResolvedValueOnce({ structuredContent: {} })
    await act(() => call())
    expect(result.current).toEqual([])
  })
})
