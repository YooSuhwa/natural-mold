import { act, fireEvent } from '@testing-library/react'
import { render, userEvent, waitFor, within } from '../../../../tests/test-utils'
import {
  AssistantRuntimeProvider,
  AuiConfig,
  MessagePrimitive,
  ThreadPrimitive,
  Tools,
  useExternalStoreRuntime,
  type ThreadMessageLike,
} from '@assistant-ui/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { noteMcpAppCallConnection } from '@/lib/chat/mcp-apps/call-connection'
import { projectMcpApp } from '@/lib/chat/mcp-apps/metadata'
import { createMoldyMcpAppRenderer } from '@/lib/chat/mcp-apps/renderer'
import { createMcpAppsScopedFetch } from '@/lib/chat/mcp-apps/scoped-fetch'
import { apiFetch } from '@/lib/api/client'
import { credentialsApi } from '@/lib/api/credentials'
import { ApiError } from '@/lib/api/errors'
import { wireRequirement } from '@/lib/chat/__tests__/connection-requirement-fixtures'
import { AgUiActivityProvider } from '../activity-context'
import { MoldyAgUiBoundTool } from '../activity-widget'
import type { AgUiActivitySnapshot } from '../chat-history-types'

vi.mock('@/lib/api/client', async (original) => ({
  ...(await original<typeof import('@/lib/api/client')>()),
  apiFetch: vi.fn(),
}))
vi.mock('@/lib/api/readiness', () => ({
  readinessApi: { get: vi.fn(), notifyOwner: vi.fn(), summary: vi.fn() },
}))
vi.mock('@/lib/api/credentials', () => ({
  credentialsApi: { list: vi.fn(), listTypes: vi.fn(), create: vi.fn(), startOAuth2: vi.fn() },
  systemCredentialsApi: {},
}))
vi.mock('@/lib/api/tools', () => ({
  toolsApi: {
    get: vi.fn(async () => ({ id: 'tool-1', credential_mode: 'per_user', credential_id: null })),
  },
}))

const threadA = '304d9a10-3b6c-4be0-a8a3-7efd71156e9a'
const threadB = 'b3dcf3af-d3c2-47ba-978e-fd64972afd10'
const runId = '45206ae0-c53f-4be6-9ef2-a6968ca04ab5'
const bindingId = 'bff36309-e8ad-4745-8080-1f76f33099ee'
const toolCallId = 'call/maps:1'
const publicToolCallId = 'tool-741a7b07d66c26375a19a7ae18c19cf05a107aa3ef44b505ee98e1917c481c56'
const childId = 'child-bda589ad-368b-5292-a067-7e2d08d8f1d2'
const ownerId = 'child-answer'
const uri = 'ui://maps/widget.html'
const messages: ThreadMessageLike[] = [
  {
    id: childId,
    role: 'assistant',
    content: [
      {
        type: 'tool-call',
        toolName: 'show_map',
        toolCallId: publicToolCallId,
        parentId: ownerId,
        args: { city: 'Seoul' },
        argsText: '{"city":"Seoul"}',
        result: 'Map ready',
      },
    ],
  },
]
const activities: AgUiActivitySnapshot[] = [
  {
    type: 'ACTIVITY_SNAPSHOT',
    messageId: 'map-pointer',
    activityType: 'moldy.mcp_app',
    parentMessageId: ownerId,
    subagentRunId: childId,
    content: {
      binding_id: bindingId,
      run_id: runId,
      tool_call_id: toolCallId,
      public_tool_call_id: publicToolCallId,
    },
  },
]
const source = {
  mcp_app: {
    version: 1,
    run_id: runId,
    binding_id: bindingId,
    resource_uri: uri,
    tool_meta: { ui: { resourceUri: uri } },
  },
  structured_content: { city: 'Seoul' },
}

function AssistantRow() {
  return (
    <MessagePrimitive.Root>
      <MessagePrimitive.Parts>
        {({ part }) =>
          part.type === 'tool-call' ? (
            <MoldyAgUiBoundTool toolUI={part.toolUI}>
              <span data-testid="standard-tool" />
            </MoldyAgUiBoundTool>
          ) : null
        }
      </MessagePrimitive.Parts>
    </MessagePrimitive.Root>
  )
}
const renderers = { AssistantMessage: AssistantRow, UserMessage: () => null }
function Harness({
  conversationId,
  pointers = activities,
}: {
  conversationId: string
  pointers?: readonly AgUiActivitySnapshot[]
}) {
  const runtime = useExternalStoreRuntime({
    messages,
    isRunning: false,
    onNew: async () => {},
    convertMessage: (message) => message,
  })
  const config = AuiConfig({
    tools: Tools({
      mcpApp: createMoldyMcpAppRenderer({
        conversationId,
        fallback: <span data-testid="loading-widget" />,
      }),
    }),
  })
  return (
    <AgUiActivityProvider conversationId={conversationId} activities={pointers}>
      <AssistantRuntimeProvider runtime={runtime} config={config}>
        <ThreadPrimitive.Root>
          <ThreadPrimitive.Messages components={renderers} />
        </ThreadPrimitive.Root>
      </AssistantRuntimeProvider>
    </AgUiActivityProvider>
  )
}

afterEach(() => {
  vi.mocked(apiFetch).mockReset()
  vi.mocked(credentialsApi.listTypes).mockReset()
  noteMcpAppCallConnection(threadA, { runId, toolCallId }, [])
})

describe('mounted widget authorization', () => {
  it('keeps the generic tool and sends no request for a pointer missing its public tool ID', () => {
    const incomplete = activities.map((activity) => ({
      ...activity,
      content: { binding_id: bindingId, run_id: runId, tool_call_id: publicToolCallId },
    }))
    const view = render(<Harness conversationId={threadA} pointers={incomplete} />)
    expect(view.getByTestId('standard-tool')).toBeInTheDocument()
    expect(apiFetch).not.toHaveBeenCalled()
  })

  it('ignores a pending private response after switching threads', async () => {
    const pending = Promise.withResolvers<unknown>()
    vi.mocked(apiFetch).mockImplementation((path) =>
      path.includes(threadA) ? pending.promise : Promise.reject(new Error('not found')),
    )
    const view = render(<Harness conversationId={threadA} />)
    await waitFor(() => expect(vi.mocked(apiFetch).mock.calls).toHaveLength(1))
    const [firstPath, firstOptions] = vi.mocked(apiFetch).mock.calls[0] ?? []
    expect(firstPath).toBe(
      `/api/conversations/${threadA}/runs/${runId}/mcp-apps/call%2Fmaps%3A1?binding_id=${bindingId}`,
    )
    expect(firstOptions).toEqual(expect.objectContaining({ method: 'GET', cache: 'no-store' }))

    view.rerender(<Harness conversationId={threadB} />)
    await waitFor(() => expect(vi.mocked(apiFetch).mock.calls).toHaveLength(2))
    expect(firstOptions?.signal?.aborted).toBe(true)
    await act(async () => {
      pending.resolve(source)
      await pending.promise
    })
    expect(view.getByTestId('standard-tool')).toBeInTheDocument()
    expect(vi.mocked(apiFetch).mock.calls.some(([, options]) => options?.method === 'POST')).toBe(
      false,
    )
  })

  it('drops an existing frame when returning to the page with revoked access', async () => {
    let allowed = true
    vi.mocked(apiFetch).mockImplementation(async (_path, options) => {
      if (options?.method === 'POST')
        return { uri, html: '<main>Map</main>', mimeType: 'text/html;profile=mcp-app' }
      if (allowed) return source
      throw new Error('not found')
    })
    const view = render(<Harness conversationId={threadA} />)
    await waitFor(() =>
      expect(view.container.querySelector('[data-mcp-app-resource]')).toHaveAttribute(
        'data-mcp-app-resource',
        uri,
      ),
    )
    expect(apiFetch).toHaveBeenCalledWith(
      `/api/conversations/${threadA}/runs/${runId}/mcp-apps/call%2Fmaps%3A1`,
      expect.objectContaining({ method: 'POST' }),
    )
    allowed = false
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await waitFor(() => expect(view.getByTestId('standard-tool')).toBeInTheDocument())
    expect(view.container.querySelector('[data-mcp-app-resource]')).toBeNull()
    expect(
      vi.mocked(apiFetch).mock.calls.filter(([, options]) => options?.method === 'GET'),
    ).toHaveLength(2)
  })
})

describe('a widget the connection stopped (stage 5, MCP Apps)', () => {
  const connectionError = () =>
    new ApiError(409, 'credential_binding_required', 'connect your own account to this server', {
      code: 'credential_binding_required',
      message: 'connect your own account to this server',
      connection: { requirements: [wireRequirement({ phase: 'in_run' })] },
    })

  function expectNoContinueCard(view: ReturnType<typeof render>) {
    const card = view.getByRole('region', { name: 'Confluence 연결이 필요해요' })
    expect(card).toHaveTextContent('Confluence 계정을 연결한 뒤 다시 요청해 주세요.')
    expect(card).not.toHaveTextContent('이어서 진행할게요')
    expect(view.queryByRole('button', { name: '다시 시도' })).not.toBeInTheDocument()
    expect(view.container.querySelector('[data-mcp-app-resource]')).toBeNull()
  }

  it('shows the host card with the noContinue copy when the widget result is refused', async () => {
    const open = vi.spyOn(window, 'open')
    vi.mocked(apiFetch).mockRejectedValue(connectionError())
    const view = render(<Harness conversationId={threadA} />)
    await waitFor(() => expect(view.getByRole('region')).toBeInTheDocument())
    expect(view.getByTestId('standard-tool')).toBeInTheDocument()
    expectNoContinueCard(view)
    expect(open).not.toHaveBeenCalled()
    open.mockRestore()
  })

  it('shows the host card under the fallback when the widget resource is refused', async () => {
    vi.mocked(apiFetch).mockImplementation(async (_path, options) => {
      if (options?.method === 'POST') throw connectionError()
      return source
    })
    const view = render(<Harness conversationId={threadA} />)
    await waitFor(() => expect(view.getByRole('region')).toBeInTheDocument())
    expect(view.getByTestId('loading-widget')).toBeInTheDocument()
    expectNoContinueCard(view)
  })

  it('shows the host card beside the loaded frame when a call from the frame is refused', async () => {
    let refuse = true
    vi.mocked(apiFetch).mockImplementation(async (_path, options) => {
      const body = typeof options?.body === 'string' ? JSON.parse(options.body) : {}
      if (body.method === 'tools/call') {
        if (refuse) throw connectionError()
        return { content: [] }
      }
      if (options?.method === 'POST')
        return { uri, html: '<main>Map</main>', mimeType: 'text/html;profile=mcp-app' }
      return source
    })
    const view = render(<Harness conversationId={threadA} />)
    await waitFor(() =>
      expect(view.container.querySelector('[data-mcp-app-resource]')).not.toBeNull(),
    )
    const serverId = projectMcpApp(source, toolCallId, 'Map ready', { runId, bindingId })?.app
      .serverId
    const callFromFrame = () =>
      createMcpAppsScopedFetch(threadA)('/scoped', {
        method: 'POST',
        body: JSON.stringify({ method: 'tools/call', params: { name: 'show_map', serverId } }),
      })

    await act(async () => {
      await expect(callFromFrame()).rejects.toBeInstanceOf(ApiError)
    })
    const card = view.getByRole('region', { name: 'Confluence 연결이 필요해요' })
    expect(card).toHaveTextContent('Confluence 계정을 연결한 뒤 다시 요청해 주세요.')
    expect(view.queryByRole('button', { name: '다시 시도' })).not.toBeInTheDocument()
    expect(view.container.querySelector('[data-mcp-app-resource]')).not.toBeNull()

    refuse = false
    await act(async () => {
      await callFromFrame()
    })
    expect(view.queryByRole('region')).not.toBeInTheDocument()
  })

  it('keeps the host card when a later call from the frame fails for another reason', async () => {
    let failure: 'connection' | 'other' | null = 'connection'
    vi.mocked(apiFetch).mockImplementation(async (_path, options) => {
      const body = typeof options?.body === 'string' ? JSON.parse(options.body) : {}
      if (body.method === 'tools/call') {
        if (failure === 'connection') throw connectionError()
        if (failure === 'other') throw new ApiError(500, 'mcp_app_call_failed', 'x')
        return { content: [] }
      }
      if (options?.method === 'POST')
        return { uri, html: '<main>Map</main>', mimeType: 'text/html;profile=mcp-app' }
      return source
    })
    const view = render(<Harness conversationId={threadA} />)
    await waitFor(() =>
      expect(view.container.querySelector('[data-mcp-app-resource]')).not.toBeNull(),
    )
    const serverId = projectMcpApp(source, toolCallId, 'Map ready', { runId, bindingId })?.app
      .serverId
    const callFromFrame = () =>
      createMcpAppsScopedFetch(threadA)('/scoped', {
        method: 'POST',
        body: JSON.stringify({ method: 'tools/call', params: { name: 'show_map', serverId } }),
      })

    await act(async () => {
      await expect(callFromFrame()).rejects.toBeInstanceOf(ApiError)
    })
    expect(view.getByRole('region', { name: 'Confluence 연결이 필요해요' })).toBeInTheDocument()

    failure = 'other'
    await act(async () => {
      await expect(callFromFrame()).rejects.toBeInstanceOf(ApiError)
    })
    expect(view.getByRole('region', { name: 'Confluence 연결이 필요해요' })).toBeInTheDocument()

    failure = null
    await act(async () => {
      await callFromFrame()
    })
    expect(view.queryByRole('region')).not.toBeInTheDocument()
  })

  it('keeps the host card when the frame only lists its resources', async () => {
    let refuse = true
    vi.mocked(apiFetch).mockImplementation(async (_path, options) => {
      const body = typeof options?.body === 'string' ? JSON.parse(options.body) : {}
      if (body.method === 'tools/call') {
        if (refuse) throw connectionError()
        return { content: [] }
      }
      if (body.method === 'resources/list') return { resources: [] }
      if (options?.method === 'POST')
        return { uri, html: '<main>Map</main>', mimeType: 'text/html;profile=mcp-app' }
      return source
    })
    const view = render(<Harness conversationId={threadA} />)
    await waitFor(() =>
      expect(view.container.querySelector('[data-mcp-app-resource]')).not.toBeNull(),
    )
    const serverId = projectMcpApp(source, toolCallId, 'Map ready', { runId, bindingId })?.app
      .serverId
    const fromFrame = (method: string) =>
      createMcpAppsScopedFetch(threadA)('/scoped', {
        method: 'POST',
        body: JSON.stringify({ method, params: { name: 'show_map', serverId } }),
      })

    await act(async () => {
      await expect(fromFrame('tools/call')).rejects.toBeInstanceOf(ApiError)
    })
    await act(async () => {
      await fromFrame('resources/list')
    })
    expect(view.getByRole('region', { name: 'Confluence 연결이 필요해요' })).toBeInTheDocument()

    refuse = false
    await act(async () => {
      await fromFrame('tools/call')
    })
    expect(view.queryByRole('region')).not.toBeInTheDocument()
  })

  it('restores a widget whose own key stopped working as one host card without loading the frame', async () => {
    const keyRefused = new ApiError(
      403,
      'mcp_app_auth_unavailable',
      'MCP authentication is unavailable',
      {
        code: 'mcp_app_auth_unavailable',
        message: 'MCP authentication is unavailable',
        connection: {
          requirements: [
            wireRequirement(
              { reason: 'expired', phase: 'in_run' },
              { kind: 'api_key', credential_id: 'own-key', definition_key: 'http_bearer' },
            ),
          ],
        },
      },
    )
    vi.mocked(apiFetch).mockRejectedValue(keyRefused)
    const view = render(<Harness conversationId={threadA} />)
    const title = 'Confluence 키를 다시 등록해 주세요'
    const card = await view.findByRole('region', { name: title })
    expect(card).toHaveTextContent('Confluence 계정을 연결한 뒤 다시 요청해 주세요.')
    expect(card).not.toHaveTextContent('이어서 진행할게요')
    expect(view.getAllByRole('region')).toHaveLength(1)
    expect(view.getByTestId('standard-tool')).toBeInTheDocument()
    expect(view.container.querySelector('[data-mcp-app-resource]')).toBeNull()

    act(() => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await waitFor(() =>
      expect(
        vi.mocked(apiFetch).mock.calls.filter(([, options]) => options?.method === 'GET'),
      ).toHaveLength(2),
    )
    await view.findByRole('region', { name: title })
    expect(view.getAllByRole('region')).toHaveLength(1)
    expect(vi.mocked(apiFetch).mock.calls.some(([, options]) => options?.method === 'POST')).toBe(
      false,
    )
  })

  it('keeps an open key dialog and the typed key when the page is shown again and still refused', async () => {
    vi.mocked(credentialsApi.listTypes).mockResolvedValue([
      {
        key: 'jira_api',
        display_name: 'Jira API',
        category: 'api',
        extends: [],
        properties: [
          { name: 'api_key', display_name: 'API Key', kind: 'password', required: true },
        ],
        has_test: false,
        has_oauth: false,
      },
    ])
    const keyRefused = () =>
      new ApiError(409, 'credential_binding_required', 'x', {
        code: 'credential_binding_required',
        message: 'x',
        connection: {
          requirements: [
            wireRequirement(
              { phase: 'in_run', reason: 'expired' },
              { kind: 'api_key', credential_id: 'c-old', definition_key: 'jira_api' },
              { id: 'tool-1', type: 'tool', name: 'Jira' },
            ),
          ],
        },
      })
    vi.mocked(apiFetch).mockImplementation(async () => {
      throw keyRefused()
    })
    const view = render(<Harness conversationId={threadA} />)
    const card = await view.findByRole('region')
    await userEvent.click(within(card).getByRole('button', { name: '키 등록하기' }))
    const dialog = await view.findByRole('dialog')
    fireEvent.change(await within(dialog).findByLabelText(/API Key/), {
      target: { value: 'half-typed' },
    })

    act(() => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await waitFor(() =>
      expect(
        vi.mocked(apiFetch).mock.calls.filter(([, options]) => options?.method === 'GET'),
      ).toHaveLength(2),
    )
    await act(async () => {})
    expect(view.getByRole('region', { hidden: true })).toBe(card)
    expect(view.getByRole('dialog')).toBe(dialog)
    expect(within(dialog).getByLabelText(/API Key/)).toHaveValue('half-typed')
  })

  it('keeps an open key dialog and the typed key from a refused call in the frame when the page is shown again', async () => {
    vi.mocked(credentialsApi.listTypes).mockResolvedValue([
      {
        key: 'jira_api',
        display_name: 'Jira API',
        category: 'api',
        extends: [],
        properties: [
          { name: 'api_key', display_name: 'API Key', kind: 'password', required: true },
        ],
        has_test: false,
        has_oauth: false,
      },
    ])
    const keyRefused = () =>
      new ApiError(409, 'credential_binding_required', 'x', {
        code: 'credential_binding_required',
        message: 'x',
        connection: {
          requirements: [
            wireRequirement(
              { phase: 'in_run', reason: 'expired' },
              { kind: 'api_key', credential_id: 'c-old', definition_key: 'jira_api' },
              { id: 'tool-1', type: 'tool', name: 'Jira' },
            ),
          ],
        },
      })
    const reload = Promise.withResolvers<unknown>()
    let gets = 0
    vi.mocked(apiFetch).mockImplementation(async (_path, options) => {
      const body = typeof options?.body === 'string' ? JSON.parse(options.body) : {}
      if (body.method === 'tools/call') throw keyRefused()
      if (options?.method === 'POST')
        return { uri, html: '<main>Map</main>', mimeType: 'text/html;profile=mcp-app' }
      gets += 1
      return gets === 1 ? source : reload.promise
    })
    const view = render(<Harness conversationId={threadA} />)
    await waitFor(() =>
      expect(view.container.querySelector('[data-mcp-app-resource]')).not.toBeNull(),
    )
    const serverId = projectMcpApp(source, toolCallId, 'Map ready', { runId, bindingId })?.app
      .serverId
    await act(async () => {
      await expect(
        createMcpAppsScopedFetch(threadA)('/scoped', {
          method: 'POST',
          body: JSON.stringify({ method: 'tools/call', params: { name: 'show_map', serverId } }),
        }),
      ).rejects.toBeInstanceOf(ApiError)
    })
    const card = await view.findByRole('region')
    await userEvent.click(within(card).getByRole('button', { name: '키 등록하기' }))
    const dialog = await view.findByRole('dialog')
    fireEvent.change(await within(dialog).findByLabelText(/API Key/), {
      target: { value: 'half-typed' },
    })

    act(() => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await waitFor(() => expect(gets).toBe(2))
    await act(async () => {})
    expect(view.container.querySelector('[data-mcp-app-resource]')).toBeNull()
    expect(view.getByRole('region', { hidden: true })).toBe(card)
    expect(view.getByRole('dialog')).toBe(dialog)
    expect(within(dialog).getByLabelText(/API Key/)).toHaveValue('half-typed')

    await act(async () => {
      reload.resolve(source)
      await reload.promise
    })
    await waitFor(() =>
      expect(view.container.querySelector('[data-mcp-app-resource]')).not.toBeNull(),
    )
    expect(view.getByRole('region', { hidden: true })).toBe(card)
    expect(view.getByRole('dialog')).toBe(dialog)
    expect(within(dialog).getByLabelText(/API Key/)).toHaveValue('half-typed')
  })

  it('does not show the old frame when the page is shown again after a refused call and the widget fails', async () => {
    let allowed = true
    vi.mocked(apiFetch).mockImplementation(async (_path, options) => {
      const body = typeof options?.body === 'string' ? JSON.parse(options.body) : {}
      if (body.method === 'tools/call') throw connectionError()
      if (options?.method === 'POST')
        return { uri, html: '<main>Map</main>', mimeType: 'text/html;profile=mcp-app' }
      if (allowed) return source
      throw new Error('not found')
    })
    const view = render(<Harness conversationId={threadA} />)
    await waitFor(() =>
      expect(view.container.querySelector('[data-mcp-app-resource]')).not.toBeNull(),
    )
    const serverId = projectMcpApp(source, toolCallId, 'Map ready', { runId, bindingId })?.app
      .serverId
    await act(async () => {
      await expect(
        createMcpAppsScopedFetch(threadA)('/scoped', {
          method: 'POST',
          body: JSON.stringify({ method: 'tools/call', params: { name: 'show_map', serverId } }),
        }),
      ).rejects.toBeInstanceOf(ApiError)
    })
    await view.findByRole('region', { name: 'Confluence 연결이 필요해요' })

    allowed = false
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await waitFor(() =>
      expect(
        vi.mocked(apiFetch).mock.calls.filter(([, options]) => options?.method === 'GET'),
      ).toHaveLength(2),
    )
    await act(async () => {})
    expect(view.container.querySelector('[data-mcp-app-resource]')).toBeNull()
    expect(view.getByTestId('standard-tool')).toBeInTheDocument()
  })

  it('removes the host card when the page is shown again and the widget fails for another reason', async () => {
    let refuse = true
    vi.mocked(apiFetch).mockImplementation(async () => {
      throw refuse ? connectionError() : new Error('not found')
    })
    const view = render(<Harness conversationId={threadA} />)
    await view.findByRole('region', { name: 'Confluence 연결이 필요해요' })

    refuse = false
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await waitFor(() => expect(view.queryByRole('region')).not.toBeInTheDocument())
    expect(view.getByTestId('standard-tool')).toBeInTheDocument()
    expect(
      vi.mocked(apiFetch).mock.calls.filter(([, options]) => options?.method === 'GET'),
    ).toHaveLength(2)
  })

  it('keeps the plain fallback for a refusal without a connection', async () => {
    vi.mocked(apiFetch).mockRejectedValue(new ApiError(403, 'mcp_app_auth_unavailable', 'x'))
    const view = render(<Harness conversationId={threadA} />)
    await waitFor(() => expect(apiFetch).toHaveBeenCalled())
    expect(view.getByTestId('standard-tool')).toBeInTheDocument()
    expect(view.queryByRole('region')).not.toBeInTheDocument()
  })
})
