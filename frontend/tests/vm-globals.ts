import * as streams from 'node:stream/web'
import { BroadcastChannel, MessageChannel, MessagePort } from 'node:worker_threads'

const target = globalThis as unknown as Record<string, unknown>
const missingInVmContext = { ...streams, BroadcastChannel, MessageChannel, MessagePort }
for (const [name, value] of Object.entries(missingInVmContext)) target[name] ??= value
