/** Inspect the bytes read by a real Rooms client without opening a second subscription. */
import assert from 'node:assert/strict'
import { createRequire } from 'node:module'

const requireFrontend = createRequire(new URL('../../frontend/package.json', import.meta.url))
const { parseSSEStream, verifyEvents } = requireFrontend('@ag-ui/client')
const { EventSchema } = requireFrontend('@ag-ui/core/schemas')
const { Subject, map } = requireFrontend('rxjs')

function instrument({ origins, binding }) {
  const stopKey = binding + 'Stop'
  if (!/^https?:$/.test(location.protocol) || window !== window.top || window[stopKey]) return
  const originalFetch = window.fetch
  const documentId = crypto.randomUUID()
  let active = true, next = 0
  const trackedFetch = async (...args) => {
    const response = await originalFetch.call(window, ...args)
    const url = new URL(response.url || location.href)
    if (!active || !origins.includes(url.origin) || !response.ok || !response.body ||
      response.headers.get('content-type')?.split(';')[0].trim() !== 'text/event-stream') return response
    const [, roomId, assignmentId] = /^\/api\/rooms\/([^/]+)\/(?:assignments\/([^/]+)\/)?ag-ui$/.exec(url.pathname) ?? []
    const method = (args[1]?.method ?? args[0]?.method ?? 'GET').toUpperCase()
    const commandRoom = method === 'POST' && /^\/api\/rooms\/([^/]+)\/commands$/.exec(url.pathname)?.[1]
    const observation = method === 'GET' && Boolean(roomId)
    if (!observation && !commandRoom) return response
    const id = documentId + ':' + (++next)
    const send = (message) => active ? window[binding]({ id, ...message }) : Promise.resolve()
    let requestId, operation, requestRunId, requestThreadId
    if (commandRoom && typeof args[1]?.body === 'string') {
      const command = JSON.parse(args[1].body)
      requestId = command.forwardedProps?.moldy?.clientRequestId
      operation = command.forwardedProps?.moldy?.operation
      requestRunId = command.runId
      requestThreadId = command.threadId
    }
    await send({ type: 'open', roomId: roomId || commandRoom, assignmentId: assignmentId ?? null,
      observation, requestId, operation, requestRunId, requestThreadId })
    const stream = response.body
    const getReader = stream.getReader.bind(stream)
    stream.getReader = (...options) => {
      const reader = getReader(...options)
      const read = reader.read.bind(reader)
      const cancel = reader.cancel.bind(reader)
      reader.read = async (...readOptions) => {
        let result
        try {
          result = await read(...readOptions)
        } catch (error) {
          await send({ type: 'interrupt' })
          throw error
        }
        if (!active) return result
        if (result.done) {
          await send({ type: 'end' })
        } else if (result.value.byteLength > 1024 * 1024) {
          await send({ type: 'overflow' })
        } else {
          const bytes = result.value
          let binary = ''
          for (let i = 0; i < bytes.length; i += 8192) {
            binary += String.fromCharCode(...bytes.subarray(i, i + 8192))
          }
          await send({ type: 'data', bytes: btoa(binary) })
        }
        return result
      }
      reader.cancel = (...reason) => {
        const cancelled = cancel(...reason)
        void send({ type: 'interrupt' }).catch(() => {})
        return cancelled
      }
      return reader
    }
    return response
  }
  window.fetch = trackedFetch
  window[stopKey] = () => {
    active = false
    if (window.fetch === trackedFetch) window.fetch = originalFetch
    delete window[stopKey]
  }
}

export async function installRoomWire(page, apiOrigins) {
  const origins = apiOrigins.map((origin) => {
    const url = new URL(origin)
    assert.equal(url.hostname, '127.0.0.1')
    return url.origin
  })
  const binding = '__roomsAcceptanceWire'
  const streams = new Map()
  const runIds = new Set()
  let watchedIds, delivered, lastReceipt
  const counts = {
    observations: 0, startedObservations: 0, detailObservations: 0, startedDetails: 0, commands: 0,
    completedCommands: 0, cursorFrames: 0, completedObservations: 0,
    interruptedObservations: 0, frames: 0, chunks: 0,
  }
  let failure, latestDocument, stopped = false, bytes = 0
  function check(condition, description) {
    if (!condition) failure ??= description
  }
  function open(message) {
    const source = new Subject()
    const stream = { source, observation: message.observation, frames: 0, terminal: false }
    streams.set(message.id, stream)
    if (stream.observation) {
      counts.observations++
      if (message.assignmentId) counts.detailObservations++
    } else {
      counts.commands++
      check(typeof message.requestId === 'string' && typeof message.operation === 'string' &&
        message.roomId === message.requestThreadId && message.requestRunId === `mctl1:${message.operation}:${message.requestId}`,
      'Command request outside its room/operation scope')
    }
    stream.subscription = parseSSEStream(source).pipe(map((frame) => EventSchema.parse(frame)), verifyEvents()).subscribe({
      next(event) {
        counts.frames++
        stream.frames++
        if (stream.observation && event.name === 'moldy.room.message' && watchedIds?.has(event.value?.message?.id)) {
          delivered.add(event.value.message.id)
        }
        const type = event.type
        check(type !== 'RAW' && event.rawEvent === undefined, 'Unexpected raw public frame')
        if (type === 'RUN_STARTED') {
          check(stream.frames === 1 && !stream.runId, 'Nested or repeated subscription run')
          check(event.threadId === message.roomId && event.protocolVersion === '1.0', 'Run start outside room scope')
          stream.runId = event.runId
          if (stream.observation) {
            check(event.runId.startsWith('mroom1:subscribe:') && !runIds.has(event.runId), 'Observation run not unique')
            runIds.add(event.runId)
            counts.startedObservations++
            if (message.assignmentId) counts.startedDetails++
          } else check(event.runId === message.requestRunId, 'Run does not acknowledge this command')
        }
        if (type === 'RUN_FINISHED') {
          check(event.threadId === message.roomId && event.runId === stream.runId, 'Terminal frame outside room/run scope')
          stream.terminal = true
          if (!stream.observation) {
            check(stream.frames === 3 && stream.receipt && event.outcome?.type === 'success', 'Incomplete command receipt')
            if (!failure) lastReceipt = stream.receipt
            counts.completedCommands++
          } else counts.completedObservations++
        }
        if (type === 'CUSTOM' && event.name === 'moldy.room.cursor') {
          const cursor = event.value
          check(stream.observation && cursor?.version === 1 && cursor.roomId === message.roomId &&
            cursor.assignmentId === message.assignmentId && typeof cursor.cursor === 'string' && cursor.cursor.length > 0,
          'Cursor outside observation scope')
          counts.cursorFrames++
        }
        if (!stream.observation && stream.frames === 2) {
          check(type === 'CUSTOM' && event.name === 'moldy.command_receipt' &&
            event.value?.clientRequestId === message.requestId && event.value?.operation === message.operation &&
            event.value?.status === 'accepted' && typeof event.value?.receiptId === 'string',
          'Missing or uncorrelated command receipt')
          stream.receipt = event.value
        }
      },
      error() { failure ??= 'Room response rejected by the installed AG-UI SDK' },
    })
  }
  function finish(id, interrupted) {
    const s = streams.get(id)
    if (!s) return
    if (interrupted) s.subscription.unsubscribe()
    s.source.complete()
    if (s.observation && !s.terminal) counts.interruptedObservations++
    if (!s.observation && !interrupted) check(s.terminal, 'Command completed without its terminal receipt')
    streams.delete(id)
  }
  const exposed = await page.exposeBinding(binding, (source, message) => {
    if (stopped || failure || source.frame !== page.mainFrame()) return
    if (message.type === 'open') {
      check(counts.observations + counts.commands < 200, 'Room capture stream limit reached')
      const documentId = message.id.split(':')[0]
      if (latestDocument !== documentId) {
        for (const id of streams.keys()) finish(id, true)
        latestDocument = documentId
      }
      if (!failure) open(message)
    } else if (message.type === 'data') {
      const chunk = Buffer.from(message.bytes, 'base64')
      bytes += chunk.length
      check(bytes <= 16 * 1024 * 1024, 'Room capture byte limit reached')
      counts.chunks++
      if (!failure) streams.get(message.id)?.source.next({ type: 'data', data: chunk })
    } else if (message.type === 'overflow') {
      failure = 'Room capture chunk limit reached'
    } else {
      finish(message.id, message.type === 'interrupt')
    }
  })
  const params = { origins, binding }
  const init = await page.addInitScript(instrument, params)
  await page.evaluate(instrument, params)
  return {
    watchMessages(ids) {
      watchedIds = new Set(ids)
      delivered = new Set()
      return delivered
    },
    completedReceipt() {
      assert.equal(failure, undefined, failure)
      return lastReceipt
    },
    report() {
      assert.equal(failure, undefined, failure)
      return { ...counts, bytes, activeObservations: [...streams.values()].filter((s) => s.observation && !s.terminal).length }
    },
    async close() {
      stopped = true
      for (const id of streams.keys()) finish(id, true)
      runIds.clear()
      if (!page.isClosed()) {
        await init.dispose()
        await page.evaluate((name) => window[name + 'Stop']?.(), binding)
        await exposed.dispose()
      }
    },
  }
}
