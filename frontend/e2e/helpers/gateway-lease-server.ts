import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { createServer } from 'node:http'
import { json } from 'node:stream/consumers'
import { z } from 'zod'

export const submit = 'submit_application'
export const title = '신입 구성원 교육'
export const question = title + ' 신청서를 한 번 제출해 주세요.'
export const followUp = '신청서를 새로 보내지 말고 교육 제목만 알려 주세요.'
export const answer = '신청서 제출 내역을 살펴봤어요.'
const completion = z.object({
  model: z.string(),
  stream: z.boolean().optional(),
  messages: z.array(z.object({ role: z.string(), content: z.unknown() })),
  tools: z.array(z.object({ function: z.object({ name: z.string() }) })).optional(),
})
const rpc = z.object({
  id: z.union([z.number(), z.string()]).optional(),
  method: z.string(),
  params: z.record(z.string(), z.unknown()).optional(),
})

export async function startLeaseWriteServer(response: 'lost' | 503) {
  const apiKey = randomUUID()
  const submitted: unknown[] = []
  const modelResults: string[] = []
  const proposals: string[] = []
  const server = createServer(async (req, res) => {
    const send = (status: number, data: object) =>
      res.writeHead(status, { 'content-type': 'application/json' }).end(JSON.stringify(data))
    if (req.method !== 'POST') return send(405, {})
    const input: unknown = await json(req).catch(() => null)
    if (req.url === '/mcp') {
      const message = rpc.safeParse(input)
      if (!message.success || req.headers.authorization) return send(400, {})
      const { method, id, params } = message.data
      const ok = (result: object) => send(200, { jsonrpc: '2.0', id, result })
      if (method === 'initialize')
        return ok({
          protocolVersion: params?.protocolVersion,
          capabilities: { tools: {} },
          serverInfo: { name: 'applications', version: '1.0' },
        })
      if (method === 'tools/list')
        return ok({
          tools: [
            {
              name: submit,
              description: '교육 신청서를 제출합니다.',
              inputSchema: {
                type: 'object',
                properties: { course: { type: 'string' } },
                required: ['course'],
              },
              annotations: { readOnlyHint: false, idempotentHint: false },
            },
          ],
        })
      if (method === 'tools/call' && params?.name === submit) {
        submitted.push(params.arguments)
        if (response === 503) return send(503, { error: 'Service unavailable' })
        res.destroy()
        return
      }
      if (id === undefined) return res.writeHead(202).end()
      return send(200, { jsonrpc: '2.0', id, error: { code: -32601, message: 'Unknown method' } })
    }
    if (req.url !== '/v1/chat/completions' || req.headers.authorization !== 'Bearer ' + apiKey)
      return send(403, {})
    const body = completion.safeParse(input)
    if (!body.success) return send(400, {})
    const { model, stream, messages, tools } = body.data
    const last = messages.at(-1)
    const tool = tools?.find((entry) => entry.function.name.endsWith(submit))
    const ask = last?.role === 'user' && JSON.stringify(last.content).includes(question)
    const follow = last?.role === 'user' && JSON.stringify(last.content).includes(followUp)
    for (const message of messages) {
      if (message.role === 'tool') modelResults.push(JSON.stringify(message.content))
    }
    const call =
      ask && tool
        ? {
            id: 'call_' + randomUUID().replaceAll('-', ''),
            type: 'function',
            function: { name: tool.function.name, arguments: JSON.stringify({ course: title }) },
          }
        : null
    if (call) proposals.push(call.id)
    const meta = { id: 'chatcmpl-' + randomUUID(), created: Math.floor(Date.now() / 1000), model }
    const usage = { prompt_tokens: 28, completion_tokens: 11, total_tokens: 39 }
    const finish = call ? 'tool_calls' : 'stop'
    const content = follow ? title : answer
    if (!stream) {
      const message = call
        ? { role: 'assistant', content: null, tool_calls: [call] }
        : { role: 'assistant', content }
      return send(200, {
        ...meta,
        object: 'chat.completion',
        choices: [{ index: 0, message, finish_reason: finish }],
        usage,
      })
    }
    res.writeHead(200, { 'content-type': 'text/event-stream' })
    const frame = (choices: object[], extra = {}) => {
      const chunk = { ...meta, object: 'chat.completion.chunk', choices, ...extra }
      res.write('data: ' + JSON.stringify(chunk) + '\n\n')
    }
    const delta = call
      ? { role: 'assistant', tool_calls: [{ ...call, index: 0 }] }
      : { role: 'assistant', content }
    frame([{ index: 0, delta, finish_reason: null }])
    frame([{ index: 0, delta: {}, finish_reason: finish }])
    frame([], { usage })
    res.end('data: [DONE]\n\n')
  })
  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  const address = server.address()
  if (!address || typeof address === 'string') throw new Error('Missing loopback address')
  const origin = 'http://127.0.0.1:' + address.port
  return {
    baseUrl: origin + '/v1',
    mcp: origin + '/mcp',
    apiKey,
    submitted,
    modelResults,
    proposals,
    async close() {
      const closed = once(server, 'close')
      server.close()
      server.closeAllConnections()
      await closed
    },
  }
}
