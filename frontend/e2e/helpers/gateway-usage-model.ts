import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { createServer } from 'node:http'
import { json } from 'node:stream/consumers'
import { z } from 'zod'

const completion = z.object({
  model: z.string(),
  stream: z.boolean().optional(),
  messages: z.array(z.object({ role: z.string(), content: z.unknown() })),
  stream_options: z.object({ include_usage: z.boolean() }).nullish(),
})

type ModelReply =
  | string
  | { status: number; code: string; message: string }
  | { tool: string; args: Record<string, unknown> }

export async function startUsageModel() {
  const apiKey = randomUUID()
  const name = 'usage-' + randomUUID()
  const received = new Set<string>()
  let reply: ModelReply | ((input: string) => string) = '검토한 결과를 전달했습니다.'
  let pause: ReturnType<typeof Promise.withResolvers<void>> | undefined

  const server = createServer(async (req, res) => {
    if (req.headers.authorization !== 'Bearer ' + apiKey) {
      res.writeHead(401).end()
      return
    }
    if (req.method === 'GET' && req.url === '/v1/models') {
      res.writeHead(200, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ object: 'list', data: [{ id: name, object: 'model' }] }))
      return
    }
    if (req.method !== 'POST' || req.url !== '/v1/chat/completions') {
      res.writeHead(404).end()
      return
    }
    const parsed = completion.safeParse(await json(req).catch(() => null))
    if (!parsed.success || parsed.data.model !== name) {
      res.writeHead(400).end()
      return
    }
    const body = parsed.data
    const user = body.messages.findLast((m) => m.role === 'user')
    const input = JSON.stringify(user?.content ?? '')
    received.add(input)
    const result = typeof reply === 'function' ? reply(input) : reply
    await pause?.promise
    if (res.destroyed) return
    if (typeof result !== 'string' && 'code' in result) {
      res.writeHead(result.status, { 'Content-Type': 'application/json' })
      res.end(JSON.stringify({ error: { ...result, type: 'invalid_request_error' } }))
      return
    }
    const info = {
      id: 'chatcmpl-' + randomUUID(),
      created: Math.floor(Date.now() / 1000),
      model: name,
    }
    const message =
      typeof result === 'string'
        ? { role: 'assistant', content: result }
        : {
            role: 'assistant',
            content: null,
            tool_calls: [
              {
                id: 'call_' + randomUUID(),
                type: 'function',
                function: { name: result.tool, arguments: JSON.stringify(result.args) },
              },
            ],
          }
    const usage = { prompt_tokens: 32, completion_tokens: 12, total_tokens: 44 }
    if (!body.stream) {
      res.writeHead(200, { 'Content-Type': 'application/json' })
      res.end(
        JSON.stringify({
          ...info,
          object: 'chat.completion',
          usage,
          choices: [
            {
              index: 0,
              message,
              finish_reason: typeof result === 'string' ? 'stop' : 'tool_calls',
            },
          ],
        }),
      )
      return
    }
    if (typeof result !== 'string') {
      res.writeHead(400).end()
      return
    }
    res.writeHead(200, { 'Content-Type': 'text/event-stream' })
    const chunk = { ...info, object: 'chat.completion.chunk' }
    const frame = (choices: object[], extra = {}) =>
      res.write('data: ' + JSON.stringify({ ...chunk, choices, ...extra }) + '\n\n')
    frame([{ index: 0, delta: { role: 'assistant', content: '' }, finish_reason: null }])
    frame([{ index: 0, delta: { content: result }, finish_reason: null }])
    frame([{ index: 0, delta: {}, finish_reason: 'stop' }])
    if (body.stream_options?.include_usage) frame([], { usage })
    res.end('data: [DONE]\n\n')
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  const address = server.address()
  if (!address || typeof address === 'string') {
    server.close()
    throw new Error('로컬 가상 모델을 시작하지 못했습니다.')
  }

  function release() {
    pause?.resolve()
    pause = undefined
  }
  return {
    apiKey,
    name,
    baseURL: 'http://127.0.0.1:' + address.port + '/v1',
    received: (prompt: string) => Array.from(received).some((value) => value.includes(prompt)),
    respondWith: (next: ModelReply | ((input: string) => string)) => {
      reply = next
    },
    hold: () => {
      pause = Promise.withResolvers<void>()
    },
    release,
    async close() {
      release()
      const closed = once(server, 'close')
      server.close()
      server.closeAllConnections()
      await closed
    },
  }
}
