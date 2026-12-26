import { randomUUID } from 'node:crypto'
import { CAPTURE_SIZE, CAPTURE_VERSION } from '@moldy/moldy-character/capture'
import type { APIRequestContext } from '@playwright/test'
import sharp from 'sharp'
import { z } from 'zod'

import {
  API_BASE,
  type CsrfHeaders,
  apiDeleteOk,
  apiGetJson,
  apiJson,
  apiPostJson,
  loginApi,
  test,
  expect,
} from './fixtures'
import { startMcpAppsFixture } from './helpers/mcp-apps-fixture'
import { captureResourcePage } from './helpers/capture-resource-page'
import { scriptedModelId } from './helpers/scripted-model'

const idSchema = z.object({ id: z.string() })
const agentSchema = z.object({ mcp_tools: z.array(idSchema) })

async function saveCurrentAvatar(request: APIRequestContext, csrf: CsrfHeaders, agentUrl: string) {
  const appearance = z
    .object({ image_etag: z.string().min(1), version: z.number().int().nonnegative() })
    .parse(await apiGetJson(request, `${agentUrl}/appearance`))
  const buffer = await sharp({
    create: { width: CAPTURE_SIZE, height: CAPTURE_SIZE, channels: 3, background: '#d8f5e6' },
  })
    .png()
    .toBuffer()
  const response = await request.put(`${agentUrl}/image`, {
    headers: { ...csrf, 'If-Match': appearance.image_etag },
    multipart: {
      file: { name: 'avatar.png', mimeType: 'image/png', buffer },
      appearance_version: appearance.version,
      capture_version: CAPTURE_VERSION,
    },
  })
  expect(
    await apiJson(response, 'Prepare an agent with a current avatar before opening settings'),
  ).toMatchObject({
    image_appearance_version: appearance.version,
    image_capture_version: CAPTURE_VERSION,
  })
}

test('discovered MCP tool attaches, survives reload and detaches from agent settings', async ({
  page,
  request,
  errors,
}, testInfo) => {
  const fixture = await startMcpAppsFixture()
  const csrf = await loginApi(request)
  const serverName = `E2E Attach MCP ${randomUUID()}`
  let serverId: string | undefined
  let agentId: string | undefined
  try {
    serverId = idSchema.parse(
      await apiPostJson(request, `${API_BASE}/api/mcp-servers`, csrf, {
        name: serverName,
        transport: 'streamable_http',
        url: fixture.url,
      }),
    ).id
    const discovered = z
      .object({
        tools: z.array(
          idSchema.extend({
            name: z.string(),
            review_state: z.string(),
            pending_version: z.object({ fingerprint: z.string() }).nullable(),
          }),
        ),
      })
      .parse(await apiPostJson(request, `${API_BASE}/api/mcp-servers/${serverId}/discover`, csrf))
    const weather = discovered.tools.find((tool) => tool.name === 'weather')
    if (!weather?.pending_version) throw new Error('Local MCP discovery did not return weather')
    expect(weather.review_state).toBe('pending')
    const attachable = z
      .array(idSchema)
      .parse(await apiGetJson(request, `${API_BASE}/api/mcp-servers/all-tools`))
    expect(attachable.map((tool) => tool.id)).not.toContain(weather.id)
    await apiPostJson(
      request,
      `${API_BASE}/api/mcp-servers/${serverId}/tools/${weather.id}/review`,
      csrf,
      { decision: 'approve', fingerprint: weather.pending_version.fingerprint },
    )
    const modelId = await scriptedModelId(request)
    agentId = idSchema.parse(
      await apiPostJson(request, `${API_BASE}/api/agents`, csrf, {
        name: '사내 도구 연결 도우미',
        model_id: modelId,
        system_prompt: 'Use weather.',
      }),
    ).id
    const agentUrl = `${API_BASE}/api/agents/${agentId}`
    await saveCurrentAvatar(request, csrf, agentUrl)
    await page.goto(`/agents/${agentId}/settings`)
    await page.getByRole('button', { name: '추가', exact: true }).first().click()
    const dialog = page.getByRole('dialog')
    await dialog.getByRole('tab', { name: 'MCP', exact: true }).click()
    await dialog
      .getByRole('tabpanel', { name: 'MCP', exact: true })
      .getByPlaceholder('검색', { exact: true })
      .fill(serverName)
    await dialog.getByRole('button', { name: 'weather 추가', exact: true }).click()
    await expect(dialog.getByRole('button', { name: 'weather 제거', exact: true })).toBeVisible()
    await dialog.getByRole('button', { name: '닫기', exact: true }).click()
    const saved = page.waitForResponse(
      (res) => res.url() === agentUrl && res.request().method() === 'PUT',
      { timeout: 15_000 },
    )
    await page.getByRole('button', { name: '저장', exact: true }).click()
    expect(agentSchema.parse(await apiJson(await saved, 'Attach MCP')).mcp_tools).toEqual([
      expect.objectContaining({ id: weather.id }),
    ])

    await page.reload()
    await page.getByRole('button', { name: '추가', exact: true }).first().click()
    await expect(dialog.getByRole('button', { name: 'weather 제거', exact: true })).toBeVisible()
    await captureResourcePage({
      page,
      testInfo,
      state: 'agent-mcp-attached',
      evidence: dialog.getByRole('button', { name: 'weather 제거', exact: true }),
      surface: dialog,
      horizontalBoundary: dialog.locator('.moldy-dialog-body'),
      verify: async () => {
        await expect(dialog.getByRole('tab', { name: 'MCP', exact: true })).toBeVisible()
        await expect(
          dialog.getByRole('button', { name: 'weather 제거', exact: true }),
        ).toBeVisible()
      },
    })
    await dialog.getByRole('button', { name: 'weather 제거', exact: true }).click()
    await dialog.getByRole('button', { name: '닫기', exact: true }).click()
    const detached = page.waitForResponse(
      (res) => res.url() === agentUrl && res.request().method() === 'PUT',
      { timeout: 15_000 },
    )
    await page.getByRole('button', { name: '저장', exact: true }).click()
    expect(agentSchema.parse(await apiJson(await detached, 'Detach MCP')).mcp_tools).toEqual([])
    expect(agentSchema.parse(await apiGetJson(request, agentUrl)).mcp_tools).toEqual([])
    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  } finally {
    try {
      if (agentId) await apiDeleteOk(request, `${API_BASE}/api/agents/${agentId}`, csrf)
      if (serverId) await apiDeleteOk(request, `${API_BASE}/api/mcp-servers/${serverId}`, csrf)
    } finally {
      await fixture.stop()
    }
  }
})
