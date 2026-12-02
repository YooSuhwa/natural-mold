import { execFileSync } from 'node:child_process'
import { readFileSync, readdirSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const script = fileURLToPath(new URL('./db_proof.py', import.meta.url))
const python = path.resolve(path.dirname(script), '../../backend/.venv/bin/python')

/** A single read-only snapshot of the browser's disposable verify-moldy database. */
export function dbProof(state, conversationId, markers = []) {
  const input = {
    pgData: state.PG_DATA,
    runDir: state.RUN_DIR,
    port: Number(state.PG_PORT),
    user: state.PG_USER,
    password: state.PG_PASSWORD,
    database: state.PG_DATABASE,
    conversationId,
    markers,
  }
  const result = JSON.parse(
    execFileSync(python, [script], {
      input: JSON.stringify(input),
      encoding: 'utf8',
      maxBuffer: 4 * 1024 * 1024,
    }),
  )
  const logs = path.join(state.RUN_DIR, 'logs')
  const files = readdirSync(logs).filter((name) => /^(backend|worker[^/]*)\.log$/.test(name))
  result.fixtureCallsByProcess = Object.fromEntries(files.map(name => {
    const log = readFileSync(path.join(logs, name), 'utf8')
    return [name, log.match(/E2E conversation gate model invocation/g)?.length ?? 0]
  }))
  result.fixtureCalls = Object.values(result.fixtureCallsByProcess).reduce((total, n) => total + n, 0)
  return result
}
