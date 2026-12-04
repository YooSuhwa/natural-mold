import assert from "node:assert/strict"
import { readFile } from "node:fs/promises"
import { createRequire } from "node:module"
import path from "node:path"

const require = createRequire(path.join(process.cwd(), "package.json"))
const { verifyEvents } = require("@ag-ui/client")
const { EventSchema } = require("@ag-ui/core/schemas")
const { from, lastValueFrom, toArray } = require(require.resolve("rxjs", {
  paths: [path.dirname(require.resolve("@ag-ui/client"))],
}))
const transcripts = JSON.parse(await readFile(process.argv[2], "utf8"))
assert.ok(transcripts.length)
for (const raw of transcripts) {
  assert.ok(raw.length)
  const events = raw.map(frame => EventSchema.parse(frame))
  const start = events[0]
  assert.equal(start.type, "RUN_STARTED")
  assert.ok(start.runId.startsWith("mroom1:subscribe:") || start.runId.startsWith("mctl1:"))
  assert.strictEqual(start.protocolVersion, "1.0")
  for (const event of events.slice(1)) {
    assert.notEqual(event.type, "RUN_STARTED")
    assert.notEqual(event.type, "RAW")
    assert.equal(event.rawEvent, undefined)
    if (event.type === "RUN_FINISHED") {
      assert.equal(event.threadId, start.threadId)
      assert.equal(event.runId, start.runId)
    }
  }
  await lastValueFrom(from(events).pipe(verifyEvents(), toArray()))
}
