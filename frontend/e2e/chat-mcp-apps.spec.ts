import type { APIRequestContext, Response } from '@playwright/test'
import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiPostJson,
  expect,
  isRecord,
  loginApi,
  test,
  type CsrfHeaders,
} from './fixtures'
import {
  servePinnedMcpAppShim,
  startMcpAppsFixture,
  type McpAppsFixture,
} from './helpers/mcp-apps-fixture'
import {
  isKnownShimRequestFailure,
  unexpectedMcpAppsBrowserErrors,
  type ConsoleErrorObservation,
  type RequestFailureObservation,
} from './helpers/mcp-apps-network-errors'

const RESOURCE_URI = 'ui://weather/dashboard'

interface SeededMcpApp {
  readonly agentId: string
  readonly conversationId: string
  readonly runId: string
  readonly mcpServerId: string
  readonly toolCallId: string
  readonly artifact: Record<string, unknown>
}

function requiredString(value: Record<string, unknown>, key: string): string {
  const field = value[key]
  if (typeof field !== 'string' || field.length === 0) {
    throw new Error(`MCP Apps fixture response is missing ${key}`)
  }
  return field
}

async function firstModelId(request: APIRequestContext): Promise<string> {
  const body = await apiGetJson(request, `${API_BASE}/api/models`)
  if (!Array.isArray(body) || !isRecord(body[0])) {
    throw new Error('MCP Apps E2E requires one configured model')
  }
  return requiredString(body[0], 'id')
}

async function createAgent(request: APIRequestContext, csrfHeaders: CsrfHeaders): Promise<string> {
  const body = await apiPostJson(request, `${API_BASE}/api/agents`, csrfHeaders, {
    name: '서비스 안내 도우미',
    system_prompt: 'Exercise the server-owned MCP Apps fixture.',
    model_id: await firstModelId(request),
  })
  if (!isRecord(body)) throw new Error('Agent creation did not return an object')
  return requiredString(body, 'id')
}

async function createConversation(
  request: APIRequestContext,
  csrfHeaders: CsrfHeaders,
  agentId: string,
): Promise<string> {
  const body = await apiPostJson(
    request,
    `${API_BASE}/api/agents/${agentId}/conversations`,
    csrfHeaders,
    { title: 'MCP App persisted binding' },
  )
  if (!isRecord(body)) throw new Error('Conversation creation did not return an object')
  return requiredString(body, 'id')
}

async function seedMcpApp(
  request: APIRequestContext,
  csrfHeaders: CsrfHeaders,
  conversationId: string,
  serverUrl: string,
): Promise<SeededMcpApp> {
  const body = await apiPostJson(
    request,
    `${API_BASE}/api/e2e/conversations/${conversationId}/mcp-apps/fixture`,
    csrfHeaders,
    { server_url: serverUrl },
  )
  if (!isRecord(body) || !isRecord(body.artifact)) {
    throw new Error('MCP Apps seed helper did not return an artifact')
  }
  return {
    agentId: requiredString(body, 'agent_id'),
    conversationId: requiredString(body, 'conversation_id'),
    runId: requiredString(body, 'run_id'),
    mcpServerId: requiredString(body, 'mcp_server_id'),
    toolCallId: requiredString(body, 'tool_call_id'),
    artifact: body.artifact,
  }
}

function isToolCallProxyResponse(response: Response, seeded: SeededMcpApp): boolean {
  if (
    response.request().method() !== 'POST' ||
    !response
      .url()
      .endsWith(
        `/api/conversations/${seeded.conversationId}/runs/${seeded.runId}/mcp-apps/${seeded.toolCallId}`,
      )
  ) {
    return false
  }
  const body: unknown = response.request().postDataJSON()
  return isRecord(body) && body.method === 'tools/call'
}

function expectRestoredWidget(snapshot: unknown, seeded: SeededMcpApp, bindingId: string) {
  if (
    !isRecord(snapshot) ||
    !Array.isArray(snapshot.messages) ||
    !Array.isArray(snapshot.messageLinks)
  ) {
    throw new Error('The chat snapshot is missing its public messages or links')
  }
  const messages = snapshot.messages.filter(isRecord)
  const widgets = messages.filter(
    (row) => row.role === 'activity' && row.activityType === 'moldy.mcp_app',
  )
  expect(widgets).toHaveLength(1)
  const widget = widgets[0]
  if (!widget || !isRecord(widget.content)) throw new Error('Expected a bound MCP App pointer')
  const publicToolCallId = requiredString(widget.content, 'public_tool_call_id')
  expect(publicToolCallId).not.toBe(seeded.toolCallId)
  expect(widget.content).toMatchObject({
    run_id: seeded.runId,
    binding_id: bindingId,
    tool_call_id: seeded.toolCallId,
  })
  for (const privateField of [
    'mcp_app',
    'structured_content',
    'structuredContent',
    'result_meta',
  ]) {
    expect(widget.content).not.toHaveProperty(privateField)
  }
  const issuer = messages.find(
    (row) =>
      row.role === 'assistant' &&
      Array.isArray(row.toolCalls) &&
      row.toolCalls.some((call: unknown) => isRecord(call) && call.id === publicToolCallId),
  )
  if (!issuer) throw new Error('The widget has no matching public tool issuance')
  expect(messages).toContainEqual(
    expect.objectContaining({ role: 'tool', toolCallId: publicToolCallId }),
  )
  expect(snapshot.messageLinks).toContainEqual(
    expect.objectContaining({
      messageId: widget.id,
      physicalRunId: seeded.runId,
      parentMessageId: issuer.id,
      parentToolCallId: publicToolCallId,
    }),
  )
  return publicToolCallId
}

test.describe('Chat MCP Apps', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')
  test.skip(
    process.env.E2E_TEST_HELPERS_ENABLED !== 'true',
    'Requires E2E_TEST_HELPERS_ENABLED=true for a real MCP invocation binding',
  )

  test('rehydrates a real bound app and proxies its widget tool call', async ({
    baseURL,
    page,
    request,
    errors,
  }, testInfo) => {
    test.setTimeout(60_000)
    if (!baseURL) throw new Error('MCP Apps E2E requires a configured frontend URL')
    const shimRequests = await servePinnedMcpAppShim(page, new URL(baseURL).origin)
    const consoleErrors: ConsoleErrorObservation[] = []
    const requestFailures: RequestFailureObservation[] = []
    page.on('console', (message) => {
      if (message.type() !== 'error') return
      consoleErrors.push({ text: message.text(), locationUrl: message.location().url })
    })
    page.on('requestfailed', (request_) => {
      let frameUrl: string | null = null
      try {
        frameUrl = request_.frame().url()
      } catch {
      }
      requestFailures.push({
        url: request_.url(),
        errorText: request_.failure()?.errorText ?? null,
        method: request_.method(),
        resourceType: request_.resourceType(),
        frameUrl,
      })
    })
    const csrfHeaders = await loginApi(request)
    const agentId = await createAgent(request, csrfHeaders)
    let fixture: McpAppsFixture | null = null
    let seeded: SeededMcpApp | null = null

    try {
      const conversationId = await createConversation(request, csrfHeaders, agentId)
      fixture = await startMcpAppsFixture()
      const appSeed = await seedMcpApp(request, csrfHeaders, conversationId, fixture.url)
      seeded = appSeed

      expect(appSeed.agentId).toBe(agentId)
      expect(appSeed.conversationId).toBe(conversationId)
      const mcpApp = appSeed.artifact.mcp_app
      expect(isRecord(mcpApp)).toBe(true)
      if (!isRecord(mcpApp)) throw new Error('Seeded artifact is missing mcp_app')
      expect(mcpApp.run_id).toBe(appSeed.runId)
      expect(mcpApp.resource_uri).toBe(RESOURCE_URI)
      expect(mcpApp.binding_id).toMatch(/^[0-9a-f-]{36}$/i)
      expect(JSON.stringify(appSeed.artifact)).not.toContain('Authorization')
      expect(JSON.stringify(appSeed.artifact)).not.toContain(fixture.url)

      const conversationPath = `/api/conversations/${appSeed.conversationId}`
      const widgetPath = `${conversationPath}/runs/${appSeed.runId}/mcp-apps/${encodeURIComponent(appSeed.toolCallId)}`
      const bindingId = requiredString(mcpApp, 'binding_id')
      const privateReads: string[] = []
      page.on('response', (response) => {
        const url = new URL(response.url())
        if (
          response.ok() &&
          response.request().method() === 'GET' &&
          url.pathname === widgetPath
        ) {
          privateReads.push(url.searchParams.get('binding_id') ?? '')
        }
      })
      const waitForSnapshot = () =>
        page.waitForResponse(
          (response) =>
            response.request().method() === 'GET' &&
            new URL(response.url()).pathname === `${conversationPath}/ag-ui/history-page`,
        )
      const [snapshot] = await Promise.all([
        waitForSnapshot(),
        page.goto(`/agents/${appSeed.agentId}/conversations/${appSeed.conversationId}`),
      ])
      expect(snapshot.ok()).toBe(true)
      const publicToolCallId = expectRestoredWidget((await snapshot.json()).history, appSeed, bindingId)
      const app = page.locator(`[data-mcp-app-resource="${RESOURCE_URI}"]`)
      await expect(app).toBeVisible({ timeout: 20_000 })

      const appFrame = app.locator('iframe')
      await expect(appFrame).toHaveCount(1, { timeout: 20_000 })
      const frame = appFrame.contentFrame()
      await expect(frame.getByText('Weather: 23 C')).toBeVisible({ timeout: 20_000 })
      expect(privateReads).toContain(bindingId)
      expect(shimRequests()).toBeGreaterThan(0)
      const [toolResponse] = await Promise.all([
        page.waitForResponse((response) => isToolCallProxyResponse(response, appSeed)),
        frame.getByRole('button', { name: 'Refresh weather' }).click(),
      ])

      expect(toolResponse.ok()).toBe(true)
      const posted: unknown = toolResponse.request().postDataJSON()
      expect(posted).toEqual({
        method: 'tools/call',
        params: { name: 'refresh_weather', arguments: { city: 'Seoul' } },
      })
      expect(JSON.stringify(posted)).not.toContain('serverId')
      expect(JSON.stringify(posted)).not.toContain('binding_id')
      await expect(frame.getByText('Weather refreshed')).toBeVisible()
      const screenshotPath = testInfo.outputPath('mcp-apps-refreshed.png')
      await page.screenshot({ path: screenshotPath, fullPage: true })
      await testInfo.attach('mcp-apps-refreshed', {
        path: screenshotPath,
        contentType: 'image/png',
      })
      await apiDeleteOk(
        request,
        `${API_BASE}/api/mcp-servers/${appSeed.mcpServerId}`,
        csrfHeaders,
      )
      seeded = null
      const [restored] = await Promise.all([waitForSnapshot(), page.reload()])
      expect(restored.ok()).toBe(true)
      const { history: body } = await restored.json()
      if (!isRecord(body) || !Array.isArray(body.messages))
        throw new Error('Missing restored messages')
      expect(body.messages).not.toContainEqual(
        expect.objectContaining({ activityType: 'moldy.mcp_app' }),
      )
      expect(body.messages).toContainEqual(
        expect.objectContaining({ role: 'tool', toolCallId: publicToolCallId, content: '' }),
      )
      expect(body.messages).toContainEqual(
        expect.objectContaining({
          role: 'assistant',
          toolCalls: expect.arrayContaining([
            expect.objectContaining({
              id: publicToolCallId,
              function: { name: 'weather', arguments: '{}' },
            }),
          ]),
        }),
      )
      const assistant = page.locator('[data-moldy-message-role="assistant"]')
      const genericTool = assistant.getByRole('button', { name: '도구 실행 완료', exact: true })
      await expect(genericTool).toBeVisible()
      await genericTool.click()
      await expect(assistant.getByRole('button', { name: '접기', expanded: true })).toBeVisible()
      await expect(assistant).not.toContainText('Seoul')
      await expect(app).toHaveCount(0)
      const denied = await request.get(`${API_BASE}${widgetPath}`, {
        params: { binding_id: bindingId },
      })
      expect(denied.status()).toBe(404)
      testInfo.annotations.push({
        type: 'moldy.mcp-apps-authorization.v1',
        description: JSON.stringify({
          refreshToolStatus: toolResponse.status(),
          restoredSnapshotStatus: restored.status(),
          genericToolVisible: await genericTool.isVisible(),
          revokedFrameCount: await app.count(),
          revokedResultStatus: denied.status(),
        }),
      })
      const unexpectedErrors = unexpectedMcpAppsBrowserErrors(
        consoleErrors,
        requestFailures,
        new URL(page.url()).origin,
        API_BASE,
      )
      testInfo.annotations.push({
        type: 'moldy.mcp-apps-shim-telemetry.v1',
        description: JSON.stringify({ consoleErrors, requestFailures }),
      })
      expect(unexpectedErrors).toEqual({ consoleErrors: [], requestFailures: [] })
      expect(errors.console).toEqual(consoleErrors.map((error) => error.text))
      expect(errors.page).toEqual([])
      const shimFailureCodes = requestFailures
        .filter((failure) => isKnownShimRequestFailure(failure, new URL(page.url()).origin))
        .map((failure) =>
          failure.errorText === 'net::ERR_ABORTED'
            ? 'other_request_abort'
            : 'other_request_failure',
        )
      expect(errors.network).toEqual([...new Set(shimFailureCodes)].sort())
    } finally {
      await fixture?.stop()
      if (seeded) {
        await apiDeleteOk(request, `${API_BASE}/api/mcp-servers/${seeded.mcpServerId}`, csrfHeaders)
      }
      await apiDeleteOk(request, `${API_BASE}/api/agents/${agentId}`, csrfHeaders)
    }
  })
})
