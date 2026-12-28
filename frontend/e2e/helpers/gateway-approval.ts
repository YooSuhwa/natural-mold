import { once } from 'node:events'
import { createServer, type IncomingMessage, type ServerResponse } from 'node:http'
import type { APIRequestContext, Locator, Page } from '@playwright/test'
import { z } from 'zod'
import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiPostJson,
  expect,
  loginApi,
  test as base,
} from '../fixtures'
import { scriptedModelId } from './scripted-model'

export const slow = { timeout: 60_000 }
const resource = z.object({ id: z.string().uuid() })
const agentSchema = resource.extend({ runtime_name: z.string() })
export type Chat = { path: string; id: string; api: string }
export type Agent = z.infer<typeof agentSchema>

export async function send(page: Page, text: string) {
  const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
  await expect(composer).toBeEnabled(slow)
  await composer.fill(text)
  await composer.press('Enter')
}

export async function waitIdle(request: APIRequestContext, chat: Chat) {
  await expect.poll(() => apiGetJson(request, chat.api + '/runs/active'), slow).toBeNull()
}

export function button(parent: Page | Locator, name: string) {
  return parent.getByRole('button', { name, exact: true })
}

async function setup(request: APIRequestContext) {
  const csrf = await loginApi(request)
  const model = await scriptedModelId(request)
  const paths: string[] = []
  const create = async (
    kind: 'tools' | 'agents' | 'mcp-servers' | 'credentials',
    data: Record<string, unknown>,
  ) => {
    const url = API_BASE + '/api/' + kind
    const result = await apiPostJson(request, url, csrf, data)
    paths.unshift(url + '/' + resource.parse(result).id)
    return result
  }
  return {
    csrf,
    create,
    async agent(name: string, data: Record<string, unknown>) {
      return agentSchema.parse(
        await create('agents', {
          name,
          system_prompt: '요청받은 지점의 자료를 확인합니다.',
          model_id: model,
          ...data,
        }),
      )
    },
    async conversation(agent: Agent, title: string): Promise<Chat> {
      const base = '/agents/' + agent.id + '/conversations'
      const { id } = resource.parse(
        await apiPostJson(request, API_BASE + '/api' + base, csrf, { title }),
      )
      return { id, path: base + '/' + id, api: API_BASE + '/api/conversations/' + id }
    },
    async dispose() {
      const errors: unknown[] = []
      for (const path of paths) {
        try {
          await apiDeleteOk(request, path, csrf)
        } catch (error) {
          errors.push(error)
        }
      }
      if (errors.length) throw new AggregateError(errors, '승인 시나리오 정리 실패')
    },
  }
}

export type Resources = Awaited<ReturnType<typeof setup>>

export async function listen(
  handler: (req: IncomingMessage, res: ServerResponse) => void,
  onConnect?: () => void,
) {
  const server = createServer(handler)
  if (onConnect) server.on('connection', onConnect)
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  const address = server.address()
  if (!address || typeof address === 'string') throw new Error('Missing local fixture port')
  return {
    origin: 'http://127.0.0.1:' + address.port,
    async close() {
      server.close()
      server.closeAllConnections()
      await once(server, 'close')
    },
  }
}

export const test = base.extend<{ resources: Resources }>({
  resources: async ({ request }, use) => {
    const resources = await setup(request)
    try {
      await use(resources)
    } finally {
      await resources.dispose()
    }
  },
})
