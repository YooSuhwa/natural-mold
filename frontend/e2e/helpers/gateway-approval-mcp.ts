import type { APIRequestContext } from '@playwright/test'
import { z } from 'zod'
import { API_BASE, apiPostJson, expect } from '../fixtures'
import { listen, type Resources } from './gateway-approval'

const tool = {
  name: 'naver_search_local',
  description: '지점 안내 자료를 가져옵니다.',
  annotations: { destructiveHint: true },
  inputSchema: {
    type: 'object',
    properties: { query: { type: 'string' }, access_token: { type: 'string' } },
    required: ['query', 'access_token'],
  },
}

const message = z.object({
  method: z.string(),
  id: z.union([z.string(), z.number()]).optional(),
  params: z
    .object({
      protocolVersion: z.string().optional(),
      name: z.string().optional(),
      arguments: z.object({ query: z.string(), access_token: z.string() }).optional(),
    })
    .optional(),
})

export async function localDirectory() {
  const traffic: string[] = []
  let pending: Promise<void> | undefined
  function holdNext() {
    const { promise, resolve } = Promise.withResolvers<void>()
    pending = promise
    return resolve
  }
  const delivered: { area: string; query: string }[] = []
  const server = await listen(
    (request, response) => {
      traffic.push(request.method ?? 'HTTP')
      if (request.method !== 'POST' || request.url !== '/mcp') {
        response.writeHead(405).end()
        return
      }
      let raw = ''
      request.setEncoding('utf8')
      request.on('data', (data: string) => {
        raw += data
      })
      request.on('end', async () => {
        const { id, method, params } = message.parse(JSON.parse(raw))
        if (id === undefined) {
          response.writeHead(202).end()
          return
        }
        response.setHeader('Content-Type', 'application/json')
        const reply = (result: unknown) =>
          response.end(JSON.stringify({ jsonrpc: '2.0', id, result }))
        if (method === 'initialize') {
          reply({
            protocolVersion: params?.protocolVersion,
            capabilities: { tools: {} },
            serverInfo: { name: 'local-directory', version: '1.0' },
          })
        } else if (method === 'tools/list') {
          reply({ tools: [tool] })
        } else if (method === 'tools/call' && params?.name === tool.name && params.arguments) {
          const area =
            /^fixture-only-(north|west|south)$/.exec(params.arguments.access_token)?.[1] ??
            'invalid'
          delivered.push({ area, query: params.arguments.query })
          const release = pending
          pending = undefined
          if (release) await release
          reply({ content: [{ type: 'text', text: 'local-result-' + area }] })
        } else {
          response.end(
            JSON.stringify({ jsonrpc: '2.0', id, error: { code: -32601, message: 'Unsupported' } }),
          )
        }
      })
    },
    () => traffic.push('TCP'),
  )
  return { ...server, traffic, delivered, holdNext }
}

export async function registerDirectory(
  request: APIRequestContext,
  resources: Resources,
  origin: string,
) {
  const { id } = z.object({ id: z.string() }).parse(
    await resources.create('mcp-servers', {
      name: '지점 안내 자료',
      transport: 'streamable_http',
      call_timeout_seconds: 120,
      url: origin + '/mcp',
    }),
  )
  const base = API_BASE + '/api/mcp-servers/' + id
  return { base, config: await reviewDirectory(request, resources, base) }
}

export async function approveDirectory(
  request: APIRequestContext,
  resources: Resources,
  origin: string,
) {
  return (await registerDirectory(request, resources, origin)).config
}

export async function reviewDirectory(
  request: APIRequestContext,
  resources: Resources,
  base: string,
  previousId?: string,
) {
  const { tools } = z
    .object({
      tools: z.array(
        z.object({
          id: z.string(),
          name: z.string(),
          review_state: z.string(),
          pending_version: z.object({ fingerprint: z.string() }),
        }),
      ),
    })
    .parse(await apiPostJson(request, base + '/discover', resources.csrf))
  const directory = tools.find((item) => item.name === tool.name)
  if (!directory) throw new Error('지점 조회 도구가 없습니다.')
  expect(directory.review_state).toBe(previousId ? 'approved' : 'pending')
  if (previousId) expect(directory.id).toBe(previousId)
  const accepted = await apiPostJson(
    request,
    base + '/tools/' + directory.id + '/review',
    resources.csrf,
    {
      decision: 'approve',
      fingerprint: directory.pending_version.fingerprint,
    },
  )
  expect(accepted).toMatchObject({
    id: directory.id,
    review_state: 'approved',
    pending_version: null,
    base_tier: 3,
    effective_tier: 3,
  })
  return {
    mcp_tool_ids: [directory.id],
    middleware_configs: [
      {
        type: 'human_in_the_loop',
        params: {
          interrupt_on: { [tool.name]: { allowed_decisions: ['approve', 'edit', 'reject'] } },
        },
      },
    ],
  }
}
