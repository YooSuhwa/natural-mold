import { execFileSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { evidence } from './skill-replay-evidence.mjs'

export default async function ({ page, api, state, expect, step, scriptedModelId, messages }) {
  if (state.PG_DB !== 'moldy_abcd_b') throw Error('Requires VERIFY_SKILL_REPLAY=1')
  const agent = await api.post('/api/agents', {
    name: '단계 확인 ' + Date.now(),
    system_prompt: '문의 내용을 정리합니다.',
    model_id: await scriptedModelId(),
  })
  const workflow = await api.post('/api/workflows', { name: '접수 후 확인 ' + Date.now() })
  const base = '/api/workflows/' + workflow.id
  const summary = { ref: { node: 'classify', path: '/summary' } }
  const saved = await api.put(base + '/draft', {
    revision: workflow.draft_revision,
    definition: {
      schema_version: 'moldy.workflow.v1',
      inputs: [{ name: 'inquiry', type: 'string', required: true, label: '문의 내용' }],
      nodes: [
        { id: 'start', type: 'start' },
        {
          id: 'classify',
          type: 'agent',
          label: '접수',
          agent_id: agent.id,
          prompt: [{ text: '요약해 주세요. ' }, { ref: { node: 'input', path: '/inquiry' } }],
          output_schema: {
            type: 'object',
            properties: { summary: { type: 'string', enum: ['배송 일정', '반품 접수'] } },
            required: ['summary'],
          },
        },
        {
          id: 'review',
          type: 'approval',
          label: '담당자 승인',
          title: [{ text: '접수 내용 확인 ' }, summary],
          timeout_minutes: 60,
        },
        { id: 'done', type: 'output', label: '출력', fields: { summary: [summary] } },
        { id: 'stop', type: 'fail', label: '거절 종료', reason: '거절했습니다.' },
      ],
      edges: [
        { from: 'start', to: 'classify' },
        { from: 'classify', to: 'review' },
        { from: 'review', to: 'done', when: 'approved' },
        { from: 'review', to: 'stop', when: 'rejected' },
      ],
    },
  })
  await api.post(base + '/publish', { revision: saved.draft_revision })
  const run = await api.post(base + '/runs', { inputs: { inquiry: '배송 일정을 알려 주세요.' } })
  const detail = () => api.get('/api/workflow-runs/' + run.id)
  await page.goto('/workflows/' + workflow.id + '/runs/' + run.id, { timeout: 120000 })
  const button = page.getByRole('button', { name: messages.workflows.runs.approve, exact: true })
  await expect(button).toBeVisible({ timeout: 60000 })
  const before = await detail()
  expect(before.status).toBe('waiting')
  expect(before.steps.map((s) => s.status)).toEqual(['completed', 'completed', 'waiting'])
  const completed = before.steps[1]
  expect(completed.output.summary).toBeTruthy()
  expect(evidence(state, completed.conversation_id)).toEqual([])
  await step('workflow-waiting')
  execFileSync(
    'bash',
    [
      fileURLToPath(new URL('../scripts/skill-replay.sh', import.meta.url)),
      state.RUN_ID,
      'restart',
    ],
    { stdio: 'inherit' },
  )
  await page.reload()
  await expect(button).toBeVisible({ timeout: 30000 })
  expect((await detail()).steps).toEqual(before.steps)
  await button.click()
  await expect.poll(async () => (await detail()).status, { timeout: 60000 }).toBe('completed')
  await page.reload()
  await expect(
    page.getByRole('heading', { name: messages.workflows.runs.output, exact: true }),
  ).toBeVisible({ timeout: 30000 })
  const after = await detail()
  expect(after.steps.map((s) => s.node_id)).toEqual(['start', 'classify', 'review', 'done'])
  expect(after.steps[1]).toEqual(completed)
  expect(after.steps[2].id).toBe(before.steps[2].id)
  expect(after.output.summary).toBe(completed.output.summary)
  expect(evidence(state, completed.conversation_id)).toEqual([])
  await step('workflow-resumed')
  return { status: after.status, stages: after.steps.map((s) => s.node_id), preserved: true }
}
