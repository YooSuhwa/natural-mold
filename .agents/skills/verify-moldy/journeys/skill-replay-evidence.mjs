import { execFileSync } from 'node:child_process'
import { statSync } from 'node:fs'
import { createHash } from 'node:crypto'
import path from 'node:path'

const hash = (v) => createHash('sha256').update(JSON.stringify(v)).digest('hex')

export function evidence(state, id) {
  if (!/^[a-f0-9-]{36}$/.test(id) || state.PG_DB !== 'moldy_abcd_b') throw Error('Invalid replay')
  const sql = `SELECT row_to_json(replay) FROM (
    SELECT p.request_id, p.path_id, p.call_id, p.plan_digest, p.plan->'call'->>1 AS tool,
    p.plan->'target'->'runner'->>0 AS adapter, p.state, p.decision, p.reasons,
    r.id AS approval, s.position, r.status AS answer, r.resumed_run_id,
    r.actions->s.position->>'cost_required' AS cost, e.provider_ref, l.amount,
    a.current_version_id AS version, a.sha256, a.extension, a.metadata_json->>'skill_plan_digest' AS proof
    FROM skill_execution_plans p
    LEFT JOIN skill_approval_actions s ON s.plan_id=p.plan_id
    LEFT JOIN approval_requests r ON r.id=s.approval_id
    LEFT JOIN skill_image_items i ON i.plan_id=p.plan_id
    LEFT JOIN skill_cost_reservations b ON b.item_id=i.item_id
    LEFT JOIN execution_effects e ON e.effect_id=b.effect_id
    LEFT JOIN execution_charge_links l ON l.effect_id=b.effect_id
    LEFT JOIN conversation_artifacts a ON a.tool_call_id=p.call_id AND a.conversation_id=p.conversation_id
    WHERE p.conversation_id='${id}' ORDER BY p.created_at
  ) replay`
  const raw = execFileSync(
    path.join(state.PG_BIN, 'psql'),
    [
      '-XAt',
      '-v',
      'ON_ERROR_STOP=1',
      '-U',
      'moldy',
      '-h',
      '127.0.0.1',
      '-p',
      state.PG_PORT,
      '-d',
      state.PG_DB,
      '-c',
      sql,
    ],
    { env: { PGPASSFILE: path.join(state.WORK, 'pgpass') }, encoding: 'utf8' },
  )
  return raw
    .trim()
    .split('\n')
    .filter(Boolean)
    .map((line, index) => {
      const {
        request_id,
        path_id,
        call_id,
        approval,
        position,
        resumed_run_id,
        provider_ref,
        proof,
        ...row
      } = JSON.parse(line)
      if (row.version && proof !== row.plan_digest)
        throw Error('Published file is missing its plan')
      return {
        ...row,
        step: index + 1,
        request: hash(request_id),
        branch: hash(path_id),
        call: hash(call_id),
        card: approval && hash([approval, position]),
        resume: resumed_run_id && hash(resumed_run_id),
        outbound: provider_ref
          ? statSync(path.join(state.WORK, 'attempts-' + hash(provider_ref))).size
          : 0,
        charges: Number(row.amount !== null),
        published: Number(Boolean(row.version)),
      }
    })
}
