import { randomUUID } from 'node:crypto'
import type { APIRequestContext, Page } from '@playwright/test'
import { z } from 'zod'
import ko from '../../messages/ko.json'
import { API_BASE, apiGetJson, expect } from '../fixtures'
import { button, listen, slow, test as base, type Agent, type Resources } from './gateway-approval'

export const account = '지점 통계 열람'
const toolSchema = z.object({
  id: z.string().uuid(),
  name: z.string(),
  tool_fingerprint: z.string().min(1),
  base_tier: z.number(),
  effective_tier: z.number(),
})
export type Tool = z.infer<typeof toolSchema>

async function dailyTools(resources: Resources) {
  const marker = randomUUID()
  const { id } = z.object({ id: z.string() }).parse(
    await resources.create('credentials', {
      name: account,
      definition_key: 'http_bearer',
      data: { token: marker },
    }),
  )
  const visits: string[] = []
  const server = await listen((req, res) => {
    const url = new URL(req.url ?? '/', 'http://127.0.0.1')
    visits.push(url.pathname + url.search)
    res.setHeader('Content-Type', 'application/json')
    if (req.headers.authorization !== 'Bearer ' + marker) {
      res.statusCode = 401
      res.end('{}')
    } else if (url.searchParams.get('scenario') === 'offline') {
      res.statusCode = 503
      res.end(JSON.stringify({ message: '점검 중' }))
    } else if (url.pathname === '/weather' || url.pathname === '/rates') {
      res.end(JSON.stringify({ receipt: 'local-' + url.pathname.slice(1) + '-ok' }))
    } else {
      res.statusCode = 404
      res.end('{}')
    }
  })
  async function register(name: string, path: string) {
    return toolSchema.parse(
      await resources.create('tools', {
        name,
        definition_key: 'http_request',
        parameters: { method: 'GET', url: server.origin + path },
        credential_id: id,
      }),
    )
  }
  try {
    const weather = await register('날씨 조회', '/weather')
    const rates = await register('환율 조회', '/rates')
    return { ...server, visits, weather, rates }
  } catch (error) {
    await server.close()
    throw error
  }
}

type Daily = Awaited<ReturnType<typeof dailyTools>>
export const test = base.extend<{ daily: Daily }>({
  daily: async ({ resources }, use) => {
    const daily = await dailyTools(resources)
    try {
      await use(daily)
    } finally {
      await daily.close()
    }
  },
})

export async function detail(page: Page, tool: Tool) {
  await page.goto('/tools')
  await page.getByRole('tab', { name: ko.tool.page.tabs.installed }).click()
  await page
    .getByRole('button')
    .filter({ has: page.getByText(tool.name, { exact: true }) })
    .click()
  const dialog = page.getByRole('dialog', { name: tool.name, exact: true })
  await expect(button(dialog, ko.tool.runPanel.run)).toBeEnabled(slow)
  return dialog
}

export async function callNames(request: APIRequestContext, agent: Agent, daily: Daily) {
  const url = API_BASE + '/api/agents/' + agent.id
  const { tools } = z
    .object({
      tools: z.array(
        z.object({ id: z.string(), call_name: z.string().regex(/^[a-zA-Z][a-zA-Z0-9_-]{0,63}$/) }),
      ),
    })
    .parse(await apiGetJson(request, url))
  function find(tool: Tool) {
    const link = tools.find((item) => item.id === tool.id)
    if (!link) throw new Error(tool.name + ' 연결이 저장되지 않았습니다.')
    return link.call_name
  }
  const weather = find(daily.weather)
  const rates = find(daily.rates)
  expect(weather).not.toBe(rates)
  return { weather, rates, prompt: 'E2E_GATEWAY_DAILY ' + weather + ' ' + rates }
}

export async function pendingApproval(
  page: Page,
  request: APIRequestContext,
  chatId: string,
  name: string,
) {
  const row = z.object({
    conversation_id: z.string().nullable(),
    actions: z.array(z.object({ name: z.string() })),
  })
  await expect
    .poll(async () => {
      const data = await apiGetJson(request, API_BASE + '/api/approvals?status=pending')
      return z
        .object({ items: z.array(row) })
        .parse(data)
        .items.filter((entry) => entry.conversation_id === chatId)
        .flatMap((entry) => entry.actions.map((action) => action.name))
    }, slow)
    .toEqual([name])
  const card = page
    .getByRole('group', { name: ko.chat.approval.approvalRequired, exact: true })
    .filter({ has: page.getByTestId('approval-approve-button') })
  await expect(card.getByTestId('approval-approve-button')).toBeEnabled(slow)
  return card
}
