import assert from 'node:assert/strict'

const TIMEOUT = 90_000

export async function observeResponse(page, target, mode) {
  const binding = 'moldyObserveWire_' + mode
  const captured = Promise.withResolvers()
  await page.exposeFunction(binding, captured.resolve)
  await page.evaluate(({ target, binding }) => {
    const fetch = window.fetch
    window.fetch = function (input, init) {
      const url = input instanceof Request ? input.url : String(input)
      const method = init?.method ?? (input instanceof Request ? input.method : 'GET')
      if (method.toUpperCase() !== 'POST' || new URL(url, location.href).href !== target) {
        return fetch.call(this, input, init)
      }
      window.fetch = fetch
      return fetch.call(this, input, init).then(response => {
        // Let the application consume the original stream with its own reader.
        void response.clone().text().then(
          text => window[binding]({ text }),
          () => window[binding]({ error: true }),
        )
        return response
      })
    }
  }, { target, binding })
  return { wire: captured.promise }
}

export async function readWire(response, captured) {
  try {
    return { wire: (await response.body()).toString('utf8'), method: 'browser-response' }
  } catch {
    // Chromium can evict a completed fetch from its Network.getResponseBody cache.
    // The clone captures the same POST and body, with no second network call.
    let timeout
    try {
      const copy = await Promise.race([captured, new Promise((_, reject) => {
        timeout = setTimeout(() => reject(new Error('original web POST body capture timed out')), TIMEOUT)
      })])
      assert.ok(typeof copy.text === 'string', 'original web POST body capture failed')
      return { wire: copy.text, method: 'browser-fetch-clone' }
    } finally {
      clearTimeout(timeout)
    }
  }
}

export function parseSse(wire) {
  return wire.split(/\r?\n\r?\n/).flatMap(block => {
    const lines = block.split(/\r?\n/)
    const data = lines.filter(line => line.startsWith('data:')).map(line => line.slice(5).trimStart()).join('\n')
    if (!data) return []
    const id = lines.find(line => line.startsWith('id:'))?.slice(3).trim()
    return [{ id, event: JSON.parse(data) }]
  })
}

export function textParts(frames) {
  return frames.filter(({ event }) => event.type === 'TEXT_MESSAGE_CONTENT').map(({ event }) => event.delta)
}

export function assertDatabase(db, before, enforced, version, site) {
  assert.equal(db.counts.inputs, 1)
  assert.equal(db.counts.runs, 1)
  assert.equal(db.counts.receipts, 1)
  assert.equal(db.counts.calls, 1)
  assert.ok(db.counts.checkpoints > 0 && db.decoded.checkpoint_writes > 0)
  assert.equal(db.counts.orphan_checkpoint_writes, 0, 'task writes reference missing checkpoints')
  assert.equal(db.fixtureCalls, before.fixtureCalls + 1, 'replaying a turn must not invoke its model')
  const apiCalls = db.fixtureCallsByProcess['backend.log'] - before.fixtureCallsByProcess['backend.log']
  if (site === 'worker') {
    assert.equal(apiCalls, 0)
    assert.ok(db.runs[0].worker)
    assert.deepEqual(db.jobs, [{
      type: enforced ? 'conversation.run@v3' : 'conversation.run',
      state: 'succeeded', attempts: 1, runId: db.runs[0].id,
    }])
  } else {
    assert.equal(apiCalls, 1)
  }
  assert.equal(db.runs[0].status, 'completed')
  assert.equal(db.inputs[0].id, db.receipts[0].inputId)
  if (enforced) {
    assert.deepEqual(db.hits, {}, 'a sensitive marker reached durable storage')
    assert.equal(db.inputs[0].inspection, 'complete')
    assert.ok(db.inputs[0].detectorVersion)
    assert.equal(db.inputs[0].policyVersion, version)
    assert.match(db.receipts[0].digestVersion, /^tenant-hmac-v1:/)
  } else {
    assert.equal(db.inputs[0].inspection, 'not_required')
    assert.equal(db.receipts[0].digestVersion, 'sha256-v1')
    assert.deepEqual(db.hits.conversations, [0])
    assert.deepEqual(db.hits.conversation_run_inputs, [0])
    assert.deepEqual(db.hits['message_event_chunks.joined'], [1])
    assert.deepEqual(db.hits.checkpoint_writes, [0, 1])
  }
  assert.equal(db.metrics.length, 1)
  const metric = db.metrics[0]
  assert.equal(metric.usageComplete, true)
  assert.equal(metric.promptTokens, 30)
  assert.equal(metric.completionTokens, 12)
  // This first-turn fixture has a long explicit pause after its first delta.
  // The existing server content predicate fires on the final values event.
  assert.ok(metric.ttftMs >= 4500 && metric.ttftMs <= metric.elapsedMs,
    'server TTFT no longer tracks first observed model content')
}

export function replayEvidence(frames) {
  return frames.flatMap(({event}) => {
    if (event.type === 'TEXT_MESSAGE_CONTENT') return [[event.type, event.messageId, event.delta]]
    if (event.type === 'RUN_FINISHED') return [[event.type, event.runId, event.usage]]
    if (event.activityType === 'moldy.usage') return [[event.activityType, event.messageId, event.content]]
    return []
  })
}
