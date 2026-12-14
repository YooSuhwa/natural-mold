import { readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'

export function checkEvidence(directory) {
  const failures = new Set()
  const log = readFileSync(join(directory, 'console.jsonl'), 'utf8')
  for (const line of log.split('\n')) {
    if (!line) continue
    const entry = JSON.parse(line)
    if (entry.type === 'pageerror') failures.add('page exception')
    if (entry.type === 'http5xx') failures.add(`HTTP ${entry.status}`)
  }
  const trace = statSync(join(directory, 'trace.zip'), { throwIfNoEntry: false })
  if (!trace?.isFile() || !trace.size) failures.add('missing trace.zip')
  if (failures.size) throw new Error(`Verification failed: ${[...failures].join(', ')}`)
}
