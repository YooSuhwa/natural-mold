import { randomUUID } from 'node:crypto'
import { z } from 'zod'

import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiJson,
  apiPostJson,
  expect,
  loginApi,
  test,
} from './fixtures'
import {
  button,
  clickForResponse,
  openNewAgentToolSettings,
  resource,
  slow,
} from './helpers/gateway-accounts'
import { startMcpAppsFixture } from './helpers/mcp-apps-fixture'
import { scriptedModelId } from './helpers/scripted-model'

const link = resource.extend({ call_name: z.string().min(1), pinned: z.boolean().default(false) })
const links = z.object({ tools: z.array(link), mcp_tools: z.array(link) })

test('search and pin same-named HTTP and MCP tools independently across reloads', async ({
  page,
  request,
  errors,
}) => {
  test.setTimeout(180_000)
  const csrf = await loginApi(request)
  const fixture = await startMcpAppsFixture()
  const suffix = randomUUID().slice(0, 8)
  const serverName = '지역 기상청 ' + suffix
  const description = '교내 관측소 ' + suffix
  let server: string | undefined
  let http: string | undefined
  let agentPath: string | undefined
  try {
    server = resource.parse(
      await apiPostJson(request, API_BASE + '/api/mcp-servers', csrf, {
        name: serverName,
        transport: 'streamable_http',
        url: fixture.url,
      }),
    ).id
    const url = API_BASE + '/api/mcp-servers/' + server
    const discovered = z
      .object({
        tools: z.array(
          resource.extend({
            name: z.string(),
            pending_version: z.object({ fingerprint: z.string() }).nullable(),
          }),
        ),
      })
      .parse(await apiPostJson(request, url + '/discover', csrf))
    const weather = discovered.tools.find((item) => item.name === 'weather')
    if (!weather?.pending_version) throw new Error('기상청의 weather 검토 요청이 없습니다.')
    await apiPostJson(request, url + '/tools/' + weather.id + '/review', csrf, {
      decision: 'approve',
      fingerprint: weather.pending_version.fingerprint,
    })
    http = resource.parse(
      await apiPostJson(request, API_BASE + '/api/tools', csrf, {
        name: weather.name,
        description,
        definition_key: 'http_request',
        parameters: {},
      }),
    ).id
    const { id } = resource.parse(
      await apiPostJson(request, API_BASE + '/api/agents', csrf, {
        name: '기상 관측 도우미 ' + suffix,
        model_id: await scriptedModelId(request),
        system_prompt: '교내와 지역의 관측 결과를 비교합니다.',
      }),
    )
    agentPath = '/api/agents/' + id
    const path = agentPath
    const save = async () => {
      const response = await clickForResponse(page, button(page, '저장'), 'PUT', path)
      const saved = links.parse(await apiJson(response, '도구 고정 설정 저장'))
      const local = saved.tools.find((tool) => tool.id === http)
      const remote = saved.mcp_tools.find((tool) => tool.id === weather.id)
      if (!local || !remote) throw new Error('같은 이름의 두 도구가 모두 연결돼야 합니다.')
      return { local, remote }
    }
    await openNewAgentToolSettings(page, id)
    await button(page, '추가').first().click(slow)
    const dialog = page.getByRole('dialog')
    for (const [tab, query] of [
      ['My Tools', description],
      ['MCP', serverName],
    ]) {
      await dialog.getByRole('tab', { name: tab, exact: true }).click(slow)
      const panel = dialog.getByRole('tabpanel', { name: tab, exact: true })
      const search = panel.getByPlaceholder('검색', { exact: true })
      await search.fill(query + ' 없음')
      await expect(panel.getByText('검색 결과가 없습니다.', { exact: true })).toBeVisible(slow)
      await search.fill(query)
      await button(panel, 'weather 추가').click(slow)
      await expect(button(panel, 'weather 추가')).toHaveCount(0, slow)
    }
    await button(dialog, '닫기').click()
    const { local, remote } = await save()
    expect(remote.call_name).not.toBe(local.call_name)
    expect(local.pinned).toBe(false)
    expect(remote.pinned).toBe(false)
    const localPin = button(page, local.call_name + ' 도구를 에이전트에 항상 표시')
    const remotePin = button(page, remote.call_name + ' 도구를 에이전트에 항상 표시')
    async function restore(localPinned: boolean, remotePinned: boolean) {
      await page.reload()
      for (const name of [local.call_name, remote.call_name]) {
        await expect(page.getByText('호출 이름 ' + name, { exact: true })).toBeVisible(slow)
      }
      await expect(localPin).toHaveAttribute('aria-pressed', String(localPinned), slow)
      await expect(remotePin).toHaveAttribute('aria-pressed', String(remotePinned), slow)
    }
    await restore(false, false)
    await remotePin.click()
    expect(await save()).toEqual({ local, remote: { ...remote, pinned: true } })
    await restore(false, true)
    await remotePin.click()
    await localPin.click()
    expect(await save()).toEqual({ local: { ...local, pinned: true }, remote })
    await restore(true, false)
    const stored = links.parse(await apiGetJson(request, API_BASE + path))
    expect(stored.tools).toContainEqual({ ...local, pinned: true })
    expect(stored.mcp_tools).toContainEqual(remote)
    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  } finally {
    await fixture.stop()
    if (agentPath) await apiDeleteOk(request, API_BASE + agentPath, csrf)
    if (http) await apiDeleteOk(request, API_BASE + '/api/tools/' + http, csrf)
    if (server) await apiDeleteOk(request, API_BASE + '/api/mcp-servers/' + server, csrf)
  }
})
