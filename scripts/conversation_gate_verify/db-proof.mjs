import { execFile, execFileSync } from 'node:child_process'
import { readFileSync, readdirSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const script = fileURLToPath(new URL('./db_proof.py', import.meta.url))
const python = path.resolve(path.dirname(script), '../../backend/.venv/bin/python')

const options = { encoding: 'utf8', maxBuffer: 4 * 1024 * 1024 }

function proofInput(state, conversationId, markers) {
  return JSON.stringify({
    pgData: state.PG_DATA,
    runDir: state.RUN_DIR,
    port: Number(state.PG_PORT),
    user: state.PG_USER,
    password: state.PG_PASSWORD,
    database: state.PG_DATABASE,
    conversationId,
    markers,
  })
}

function withFixtureCalls(state, output) {
  const result = JSON.parse(output)
  const logs = path.join(state.RUN_DIR, 'logs')
  const files = readdirSync(logs).filter((name) => /^(backend|worker[^/]*)\.log$/.test(name))
  result.fixtureCallsByProcess = Object.fromEntries(files.map(name => {
    const log = readFileSync(path.join(logs, name), 'utf8')
    return [name, log.match(/E2E conversation gate model invocation/g)?.length ?? 0]
  }))
  result.fixtureCalls = Object.values(result.fixtureCallsByProcess).reduce((total, n) => total + n, 0)
  return result
}

/** A single read-only snapshot of the browser's disposable verify-moldy database. */
export function dbProof(state, conversationId, markers = []) {
  const input = proofInput(state, conversationId, markers)
  return withFixtureCalls(state, execFileSync(python, [script], { ...options, input }))
}

/** Let the browser's local detector relay serve the app while Python inspects PostgreSQL. */
export async function dbProofAsync(state, conversationId, markers = []) {
  const input = proofInput(state, conversationId, markers)
  const output = await new Promise((resolve, reject) => {
    const child = execFile(python, [script], options, (error, stdout) => {
      if (error) reject(error)
      else resolve(stdout)
    })
    child.stdin.end(input)
  })
  return withFixtureCalls(state, output)
}
