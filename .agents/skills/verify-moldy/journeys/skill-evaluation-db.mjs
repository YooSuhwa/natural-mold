import { spawn } from 'node:child_process'
import { once } from 'node:events'
import path from 'node:path'

function connection({ state, expect }, id) {
  expect(state.PG_DB).toBe('moldy_skill_evaluation')
  expect(state.PG_DATA).toBe(path.join(state.RUN_DIR, 'pg'))
  const child = spawn(
    path.join(state.PG_BIN, 'psql'),
    [
      '-XqAtw',
      '-v',
      'ON_ERROR_STOP=1',
      '-h',
      '127.0.0.1',
      '-p',
      state.PG_PORT,
      '-U',
      'moldy',
      '-d',
      state.PG_DB,
      '-v',
      'target=' + id,
      '-v',
      'directory=' + state.PG_DATA,
    ],
    { env: { PGPASSFILE: path.join(state.WORK, 'pgpass') }, stdio: ['pipe', 'pipe', 'inherit'] },
  )
  const closed = once(child, 'close')
  async function query(statement) {
    const line = once(child.stdout, 'data', { signal: AbortSignal.timeout(30_000) })
    child.stdin.write(statement + '\n')
    const [value] = await Promise.race([line, closed])
    if (!Buffer.isBuffer(value)) throw new Error('The private PostgreSQL session ended')
    return value.toString().trim()
  }
  const finish = async () => {
    child.stdin.end()
    expect((await closed)[0]).toBe(0)
  }
  return { query, finish }
}

export async function holdReadOrWrite(ctx, id, mode) {
  const { query, finish } = connection(ctx, id)
  try {
    const scope = await query(`BEGIN;
      SET LOCAL idle_in_transaction_session_timeout = '120s';
      SELECT EXISTS(SELECT 1 FROM skill_evaluation_sets
        WHERE current_setting('data_directory') = :'directory' AND id = :'target'::uuid);
    `)
    ctx.expect(scope).toBe('t')
    const select = "SELECT id FROM skill_evaluation_sets WHERE id = :'target'::uuid"
    const held = await query(
      mode === 'save'
        ? select + ' FOR UPDATE;'
        : 'LOCK TABLE skill_evaluation_sets IN ACCESS EXCLUSIVE MODE; ' + select + ';',
    )
    ctx.expect(held).toBe(id)
    const waitForClient = () =>
      ctx.expect
        .poll(
          () =>
            query(`
      SELECT EXISTS (
        SELECT 1 FROM pg_stat_activity
        WHERE datname = current_database() AND pg_backend_pid() = ANY(pg_blocking_pids(pid))
      ) FROM (SELECT pg_stat_clear_snapshot()) AS cleared;
    `),
          { timeout: 30_000, message: 'The API is waiting for the private fixture' },
        )
        .toBe('t')
    return { waitForClient, release: finish }
  } catch (error) {
    await finish()
    throw error
  }
}

export async function historicalFailures(ctx, id) {
  const { query, finish } = connection(ctx, id)
  try {
    const inserted = await query(`WITH inserted AS (
      INSERT INTO skill_evaluation_runs
        (id, user_id, skill_id, evaluation_set_id, kind, status, error_message, created_at, updated_at, completed_at)
      SELECT gen_random_uuid(), s.user_id, s.skill_id, s.id, 'answer', 'failed', past.message,
        s.created_at, s.created_at, s.created_at
      FROM skill_evaluation_sets s
      CROSS JOIN (VALUES ('legacy_sales_error_01'), ('run_timeout')) AS past(message)
      WHERE current_setting('data_directory') = :'directory' AND s.id = :'target'::uuid
      RETURNING error_message, id
    ) SELECT json_object_agg(error_message, id) FROM inserted;`)
    return JSON.parse(inserted)
  } finally {
    await finish()
  }
}
