import { describe, expect, it, vi } from 'vitest'
import { McpAppRenderer, McpAppsRemoteHost } from '@assistant-ui/react'
import { ApiError } from '@/lib/api/errors'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { createMoldyMcpAppRenderer } from '../renderer'

vi.mock('@assistant-ui/react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@assistant-ui/react')>()
  return {
    ...actual,
    McpAppRenderer: vi.fn((options) => ({ hook: vi.fn(), args: [options] })),
    McpAppsRemoteHost: vi.fn((options) => ({ hook: vi.fn(), args: [options] })),
  }
})

describe('Moldy MCP App renderer resource', () => {
  it('uses the installed official renderer with a thread-wide scoped RemoteHost', () => {
    const fallback = <div data-testid="standard-tool-fallback" />

    createMoldyMcpAppRenderer({ conversationId: 'conversation-1', fallback })

    expect(McpAppsRemoteHost).toHaveBeenCalledWith(
      expect.objectContaining({
        url: '/api/mcp-apps/scoped/conversation-1',
        fetch: expect.any(Function),
      }),
    )
    expect(McpAppRenderer).toHaveBeenCalledWith(
      expect.objectContaining({
        fallback,
        loadingFallback: fallback,
        errorFallback: expect.any(Function),
        host: expect.objectContaining({ hook: expect.any(Function) }),
        forPart: expect.any(Function),
      }),
    )
  })

  it('denies generic browser actions for each part while leaving data calls server-bound', async () => {
    createMoldyMcpAppRenderer({ conversationId: 'conversation-1', fallback: null })
    const options = vi.mocked(McpAppRenderer).mock.calls.at(-1)?.[0]
    if (!options?.forPart) throw new Error('expected per-part MCP App policy')

    const policy = options.forPart({
      type: 'tool-call',
      toolCallId: 'call-1',
      toolName: 'render_route',
      args: {},
      argsText: '{}',
    })
    expect(policy).not.toHaveProperty('host')
    expect(policy.handlers).not.toHaveProperty('callTool')
    expect(policy.handlers).not.toHaveProperty('readResource')

    await expect(policy.handlers?.openLink?.({ url: 'https://attacker.invalid' })).rejects.toThrow(
      'MCP App capability is not granted',
    )
    await expect(policy.handlers?.sendMessage?.({ text: 'run another action' })).rejects.toThrow(
      'MCP App capability is not granted',
    )
  })

  it('gives one refusal the same connection items on every draw, and a new refusal new ones (C17)', () => {
    createMoldyMcpAppRenderer({ conversationId: 'conversation-1', fallback: null })
    const errorFallback = vi.mocked(McpAppRenderer).mock.calls.at(-1)?.[0].errorFallback
    if (typeof errorFallback !== 'function') throw new Error('expected an error fallback')
    const refusal = () =>
      new ApiError(409, 'credential_binding_required', 'Connect first', {
        connection: { requirements: [wireRequirement()] },
      })
    const requirementsOf = (error: Error) => {
      const element = errorFallback(error) as { props: { requirements: unknown[] } }
      return element.props.requirements
    }
    const first = refusal()
    expect(requirementsOf(first)).toHaveLength(1)
    expect(requirementsOf(first)).toBe(requirementsOf(first))
    expect(requirementsOf(refusal())).not.toBe(requirementsOf(first))
  })
})
