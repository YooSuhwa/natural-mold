import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { createServer } from 'node:http'
import { json } from 'node:stream/consumers'
import { z } from 'zod'

const completion = z.object({ model: z.string(), stream: z.boolean().optional() })

export async function gatewayModelServer(label: string, fixedReply?: string) {
  const apiKey = randomUUID()
  let failure: 'once' | 'always' | null = null
  let retryPending = false
  const server = createServer(async (request, response) => {
    const send = (status: number, body: object) =>
      response.writeHead(status, { 'Content-Type': 'application/json' }).end(JSON.stringify(body))
    if (request.method !== 'POST' || request.url !== '/v1/chat/completions') {
      return send(404, { error: { message: 'Unknown model operation' } })
    }
    if (request.headers.authorization !== 'Bearer ' + apiKey) {
      return send(401, { error: { message: 'Wrong model connection' } })
    }
    const body = completion.safeParse(await json(request).catch(() => null))
    if (!body.success) return send(400, { error: { message: 'Invalid model request' } })
    if (failure !== null) {
      if (failure === 'once') {
        failure = null
        retryPending = true
      }
      return send(503, {
        error: { message: 'Model temporarily unavailable', type: 'server_error' },
      })
    }
    const { model, stream } = body.data
    const message = { role: 'assistant', content: fixedReply ?? reply(model, retryPending) }
    retryPending = false
    const meta = { id: 'chatcmpl-' + randomUUID(), created: Math.floor(Date.now() / 1000), model }
    const usage = { prompt_tokens: 30, completion_tokens: 12, total_tokens: 42 }
    if (!stream) {
      return send(200, {
        ...meta,
        object: 'chat.completion',
        choices: [{ index: 0, message, finish_reason: 'stop' }],
        usage,
      })
    }
    response.writeHead(200, { 'Content-Type': 'text/event-stream' })
    const frame = (choices: object[], extra = {}) => {
      const chunk = { ...meta, object: 'chat.completion.chunk', choices, ...extra }
      response.write('data: ' + JSON.stringify(chunk) + '\n\n')
    }
    frame([{ index: 0, delta: message, finish_reason: null }])
    frame([{ index: 0, delta: {}, finish_reason: 'stop' }])
    frame([], { usage })
    response.end('data: [DONE]\n\n')
  })

  function reply(model: string, retry = false) {
    return (
      label +
      (retry ? '에서 재시도에 성공했습니다.' : '에서 답변했습니다.') +
      ' 모델은 ' +
      model +
      '입니다.'
    )
  }

  server.listen(0, '127.0.0.1')
  await once(server, 'listening')
  const address = server.address()
  if (!address || typeof address === 'string') {
    server.close()
    throw new Error('로컬 모델을 시작하지 못했습니다.')
  }
  return {
    apiKey,
    baseUrl: 'http://127.0.0.1:' + address.port + '/v1',
    reply,
    fail(mode: typeof failure) {
      failure = mode
    },
    async close() {
      const closed = once(server, 'close')
      server.close()
      server.closeAllConnections()
      await closed
    },
  }
}
