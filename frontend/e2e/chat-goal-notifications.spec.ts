import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'

import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiJson,
  apiPostJson,
  expect,
  isRecord,
  loginApi,
  test,
} from './fixtures'
import { fixtureRunInput } from './helpers/ag-ui-run-receipt'
import { isSeededScriptedModel } from './helpers/scripted-model'
import { records, stringField, waitForRunStatus } from './langgraph-v3-helpers'

const file = 'e2e-runtime-policy-artifact.md'
const finalText = 'E2E runtime artifact final content.\n'

test('a closed chat delivers one goal notification and downloads its verified file version', async ({
  page,
  context,
  request,
}) => {
  test.setTimeout(180_000)

  const headers = await loginApi(request)
  const models = records(await apiGetJson(request, `${API_BASE}/api/models`), 'models')
  const model = models.find(isSeededScriptedModel)
  if (!model) throw new Error('Missing seeded scripted model')
  const agent = await apiPostJson(request, `${API_BASE}/api/agents`, headers, {
    name: '업무 진행 도우미',
    model_id: model.id,
    system_prompt: 'Create the requested conversation artifact.',
    runtime_policy: {
      version: 1,
      filesystem: { mode: 'artifact_write' },
      todo: { enabled: true },
      summarization: { mode: 'auto' },
    },
  })
  if (!isRecord(agent)) throw new Error('Missing agent')
  const agentId = stringField(agent, 'id', 'agent')
  try {
    const created = await apiPostJson(
      request,
      `${API_BASE}/api/agents/${agentId}/conversations`,
      headers,
      { title: 'Goal notification test' },
    )
    if (!isRecord(created)) throw new Error('Missing conversation')
    const conversationId = stringField(created, 'id', 'conversation')
    const base = `${API_BASE}/api/conversations/${conversationId}`
    const chatPath = `/agents/${agentId}/conversations/${conversationId}`
    const goal = await apiJson(
      await request.put(`${base}/goal`, {
        headers,
        data: {
          expected_revision: 0,
          title: 'Create the reviewed Markdown file',
          criteria: [{ kind: 'nonempty_file', logical_path: file }],
        },
      }),
      'create goal',
    )
    if (!isRecord(goal) || !isRecord(goal.goal)) throw new Error('Missing goal')
    const goalId = stringField(goal.goal, 'id', 'goal')
    const chatTab = await context.newPage()
    await chatTab.goto(chatPath)
    await chatTab.close()

    const started = await request.post(`${base}/ag-ui/runs`, {
      headers: { ...headers, Accept: 'text/event-stream' },
      data: fixtureRunInput(conversationId, 'E2E_RUNTIME_FILESYSTEM_ARTIFACT_WRITE GOAL'),
    })
    expect(started.ok(), await started.text()).toBeTruthy()
    const initialRun = started.headers()['x-moldy-run-id']
    if (!initialRun) throw new Error('Missing physical run in AG-UI receipt')
    await waitForRunStatus(request, conversationId, initialRun, 'interrupted')
    let previous = initialRun
    for (const action of ['write_file', 'edit_file']) {
      let approvalId = ''
      await expect
        .poll(
          async () => {
            const inbox = await apiGetJson(request, API_BASE + '/api/approvals?status=pending')
            if (!isRecord(inbox)) throw new Error('Missing approval inbox')
            const pending = records(inbox.items, 'approvals').filter(
              (row) => row.conversation_id === conversationId,
            )
            if (pending.length !== 1) return []
            approvalId = stringField(pending[0], 'id', 'pending approval')
            return records(pending[0].actions, 'actions').map((row) => row.name)
          },
          { timeout: 20000 },
        )
        .toEqual([action])
      const receipt = await apiPostJson(
        request,
        API_BASE + '/api/approvals/' + approvalId + '/decision',
        headers,
        { decisions: [{ type: 'approve' }] },
      )
      expect(receipt).toMatchObject({ id: approvalId, status: 'approved', channel: 'inbox' })
      let childId = ''
      await expect
        .poll(
          async () => {
            const response = await request.get(base + '/ag-ui/snapshot')
            if (response.status() === 409) {
              expect(await response.json()).toMatchObject({
                error: { code: 'AG_UI_SNAPSHOT_REQUIRED' },
              })
              return null
            }
            const snapshot = await apiJson(response, 'Read approved run snapshot')
            if (
              !isRecord(snapshot) ||
              !snapshot.latestPhysicalRunId ||
              snapshot.latestPhysicalRunId === previous
            )
              return null
            childId = stringField(snapshot, 'latestPhysicalRunId', 'snapshot')
            const child = await apiGetJson(request, base + '/runs/' + childId)
            expect(child).toMatchObject({ parent_run_id: previous, source: 'resume' })
            return isRecord(child) ? child.status : null
          },
          { timeout: 30000 },
        )
        .toBe(action === 'edit_file' ? 'completed' : 'interrupted')
      previous = childId
    }
    const runId = previous

    let noticeId: string | undefined
    let versionId: string | undefined
    await expect
      .poll(
        async () => {
          const view = await apiGetJson(request, `${base}/goal`)
          if (!isRecord(view) || !isRecord(view.goal) || view.goal.status !== 'completed') return 0
          const evidence = view.goal.last_evidence
          if (!isRecord(evidence)) return 0
          const check = records(evidence.checks, 'goal checks').find(
            (check) => check.passed && check.logical_path === file,
          )
          if (!check) return 0
          expect(check.sha256).toBe(createHash('sha256').update(finalText).digest('hex'))
          versionId = stringField(check, 'version_id', 'verified file')
          const list = await apiGetJson(request, `${API_BASE}/api/notifications`)
          if (!isRecord(list)) throw new Error('Missing notifications')
          const rows = records(list.items, 'notifications').filter(
            (row) =>
              row.kind === 'chat_goal.completed' && isRecord(row.target) && row.target.accessible,
          )
          const matching = []
          for (const row of rows) {
            const id = stringField(row, 'id', 'notification')
            const destination = await apiGetJson(
              request,
              `${API_BASE}/api/notifications/${id}/destination`,
            )
            if (
              isRecord(destination) &&
              destination.goal_id === goalId &&
              destination.version_id === versionId &&
              destination.run_id === runId
            )
              matching.push(id)
          }
          noticeId = matching[0]
          return matching.length
        },
        { timeout: 65_000, intervals: [300, 750, 1500] },
      )
      .toBe(1)
    if (!noticeId || !versionId) throw new Error('Missing verified notification')

    await page.goto('/agents')
    await page.getByTestId('notifications-bell').click()
    const row = page.locator(`[data-notification-id="${noticeId}"]`)
    await expect(row).toContainText(/목표를 완료했어요|Your goal is complete/)
    const downloadEvent = page.waitForEvent('download')
    await row.click()
    const download = await downloadEvent
    expect(download.suggestedFilename()).toBe(file)
    const path = await download.path()
    if (!path) throw new Error('Missing downloaded file')
    expect(await readFile(path, 'utf8')).toBe(finalText)
    await expect(page).toHaveURL(new RegExp(`${chatPath}#conversation-goal$`))
    await page.reload()
    await page.getByTestId('notifications-bell').click()
    await expect(row).toBeVisible()
    await expect(row).not.toHaveAttribute('data-unread', 'true')
  } finally {
    await apiDeleteOk(request, `${API_BASE}/api/agents/${agentId}`, headers)
  }
})
