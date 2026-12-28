import { installInspectedSkill } from './helpers/skill-intake'
import { isSeededScriptedModel } from './helpers/scripted-model'
import { test, expect } from './fixtures'
import type { APIRequestContext } from '@playwright/test'
import {
  acceptedPhysicalRun,
  readAgUiRunInput,
  waitForAgUiStart,
} from './helpers/ag-ui-run-receipt'
import { observeApprovalCard } from './helpers/approval-card-observations'

import {
  usePublishedWebProtection,
  restoreCompanyPolicy,
  saveCompanyPolicy,
  type SavedCompanyPolicy,
} from './helpers/company-guardrails'

const API =
  process.env.E2E_API_BASE_URL ?? `http://localhost:${process.env.E2E_BACKEND_PORT ?? '8001'}`
const EMAIL = process.env.E2E_USER_EMAIL ?? process.env.E2E_EMAIL ?? 'playwright-e2e@moldy.dev'
const PASSWORD =
  process.env.E2E_USER_PASSWORD ?? process.env.E2E_PASSWORD ?? 'correct horse battery staple 42'
const SLOW = { timeout: 30_000 }
const ASK = 'E2E_APPROVED_GOAL_FILE'

async function login(request: APIRequestContext): Promise<Record<string, string>> {
  const res = await request.post(`${API}/api/auth/login`, {
    data: { email: EMAIL, password: PASSWORD },
  })
  expect(res.ok()).toBeTruthy()
  return { 'X-CSRF-Token': (await res.json()).csrf_token as string }
}

async function getJson<T>(request: APIRequestContext, url: string): Promise<T> {
  const res = await request.get(url)
  expect(res.ok(), `GET ${url} → ${res.status()}`).toBeTruthy()
  return (await res.json()) as T
}

async function setRelaxableToolApprovals(
  request: APIRequestContext,
  csrf: Record<string, string>,
  action: 'approval_relaxable',
): Promise<void> {
  const orgs = await getJson<{ tenant_id: string; is_active: boolean }[]>(
    request,
    `${API}/api/me/organizations`,
  )
  const tenantId = (orgs.find((row) => row.is_active) ?? orgs[0]).tenant_id
  const url = `${API}/api/tenants/${tenantId}/guardrails`
  const current = await getJson<{
    mode: string
    default_template: string | null
    locked_rules: string[]
    tool_risk: Record<string, string>
    updated_at: string
  }>(request, url)
  const res = await request.put(url, {
    headers: { ...csrf, 'If-Match': `"${current.updated_at.replace(/Z$/, '+00:00')}"` },
    data: {
      mode: current.mode,
      default_template: current.default_template,
      locked_rules: current.locked_rules,
      tool_risk: { ...current.tool_risk, code_execution: action, write_internal: action },
    },
  })
  expect(res.ok(), `PUT policy → ${res.status()} ${await res.text()}`).toBeTruthy()
}

async function toolResults(request: APIRequestContext, conversationId: string): Promise<number> {
  const body = await getJson<{ messages: { role: string; tool_call_id: string | null }[] }>(
    request,
    `${API}/api/conversations/${conversationId}/messages`,
  )
  return body.messages.filter((message) => message.role === 'tool' && message.tool_call_id).length
}

async function activeRunIdle(request: APIRequestContext, conversationId: string) {
  await expect
    .poll(
      async () =>
        (
          await getJson<{ status: string } | null>(
            request,
            `${API}/api/conversations/${conversationId}/runs/active`,
          )
        )?.status ?? 'idle',
      SLOW,
    )
    .toBe('idle')
}

test.describe('tool approval modes', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')
  test.describe.configure({ mode: 'serial' })
  test.setTimeout(150_000)

  let csrf: Record<string, string>
  let agentId = ''
  let saved: SavedCompanyPolicy | undefined

  let writerId = ''

  test.beforeAll(async ({ request }) => {
    saved = await saveCompanyPolicy(request)
    csrf = await login(request)
    await setRelaxableToolApprovals(request, csrf, 'approval_relaxable')
    const items = await getJson<
      { id: string; slug: string; installation: { installed_resource_id?: string | null } }[]
    >(request, `${API}/api/marketplace/items?resource_type=skill&source_kind=system_seed&limit=200`)
    const docx = items.find((item) => item.slug === 'docx-document')
    if (!docx) throw new Error('docx-document skill should be seeded')
    const { installed_skill_id: skillId } = await installInspectedSkill(request, csrf, docx.id)
    const models = await getJson<{ id: string; provider: string; model_name: string }[]>(
      request,
      `${API}/api/models`,
    )
    const scripted = models.find(isSeededScriptedModel)
    if (!scripted) throw new Error('document-artifact-scripted model should be seeded')
    const agent = (await (
      await request.post(`${API}/api/agents`, {
        headers: csrf,
        data: {
          name: '문서 처리 도우미',
          system_prompt: 'Use execute_in_skill exactly when the scripted model requests it.',
          model_id: scripted.id,
          skill_ids: [skillId],
        },
      })
    ).json()) as { id: string }
    agentId = agent.id
    const writer = await request.post(API + '/api/agents', {
      headers: csrf,
      data: {
        name: '대화 문서 작성 도우미',
        model_id: scripted.id,
        system_prompt: 'Write the requested conversation file.',
        runtime_policy: {
          version: 1,
          filesystem: { mode: 'artifact_write' },
          todo: { enabled: true },
          summarization: { mode: 'auto' },
          tool_approval: { paths: { chat: 'ask_all' } },
        },
      },
    })
    expect(writer.ok(), await writer.text()).toBe(true)
    writerId = (await writer.json()).id
  })

  test.afterAll(async ({ request }) => {
    csrf = await login(request)
    if (writerId) await request.delete(API + '/api/agents/' + writerId, { headers: csrf })
    if (agentId) await request.delete(`${API}/api/agents/${agentId}`, { headers: csrf })
    if (saved) await restoreCompanyPolicy(request, saved)
  })

  test.describe('private approval', () => {
    usePublishedWebProtection()
    test('uses a masked chat value only after approval without a second input', async ({
      page,
      request,
    }) => {
      csrf = await login(request)
      const response = await request.post(`${API}/api/agents/${agentId}/conversations`, {
        headers: csrf,
        data: { title: '가린 정보 사용 확인' },
      })
      expect(response.ok()).toBeTruthy()
      const { id } = (await response.json()) as { id: string }
      const secret = 'lookup-fixture@example.org'
      await page.goto(`/agents/${agentId}/conversations/${id}`)
      const composer = page
        .locator('form[data-moldy-thread-composer] textarea[data-moldy-composer-input="true"]')
        .last()
      await expect(composer).toBeVisible(SLOW)
      await composer.fill(`E2E_PRIVATE_LOOKUP ${secret}`)
      await composer.press('Enter')
      await expect(page.getByText('E2E Directory').last()).toBeVisible(SLOW)
      await expect(page.getByText('[이메일]#1', { exact: false }).last()).toBeVisible()
      await expect(page.locator('body')).not.toContainText(secret)
      expect(await toolResults(request, id)).toBe(0)
      const resumed = page.waitForRequest(
        (req) => new URL(req.url()).pathname.endsWith('/ag-ui/runs') && req.method() === 'POST',
      )
      await page.getByTestId('approval-approve-button').last().click()
      const submitted = await resumed
      expect(submitted.postData()).not.toContain(secret)
      expect(submitted.headers()['x-moldy-private-inputs']).toBeTruthy()
      await expect(page.getByText('Directory record found.').last()).toBeVisible(SLOW)
      await activeRunIdle(request, id)
      expect(await toolResults(request, id)).toBe(1)
      const history = await request.get(`${API}/api/conversations/${id}/messages`)
      expect(history.ok()).toBeTruthy()
      expect(await history.text()).not.toContain(secret)
      await page.reload()
      await expect(page.getByText('Directory record found.').last()).toBeVisible(SLOW)
      await expect(page.locator('body')).not.toContainText(secret)
    })
  })
  test('a conversation grant lifts the card for later calls', async ({ page, request, errors }) => {
    const agentId = writerId
    csrf = await login(request)
    const created = await request.post(`${API}/api/agents/${agentId}/conversations`, {
      headers: csrf,
      data: { title: '대화 허용 E2E' },
    })
    expect(created.ok(), `create conversation → ${created.status()}`).toBeTruthy()
    const conversation = (await created.json()) as { id: string }
    const view = await getJson<{ tools: { name: string; grantable: boolean }[] }>(
      request,
      `${API}/api/agents/${agentId}/tool-approval`,
    )
    expect(view.tools.find((tool) => tool.name === 'write_file')).toMatchObject({
      grantable: true,
    })
    const observer = observeApprovalCard(page, {
      apiBase: API,
      conversationId: conversation.id,
      agentId,
    })
    await page.goto(`/agents/${agentId}/conversations/${conversation.id}`)
    const form = page.locator('form[data-moldy-thread-composer]').last()
    const composer = form.locator('textarea[data-moldy-composer-input="true"]')
    const send = form.locator('button[type="submit"]')
    await expect(composer).toBeVisible(SLOW)
    await composer.fill(ASK)
    const grant = page.getByRole('button', { name: '이 대화 동안 이 도구는 묻지 않기' })
    try {
      await expect(send).toBeEnabled(SLOW)
      await composer.press('Enter')

      await expect(grant).toBeVisible(SLOW)
    } catch (error) {
      await observer.attachOnFailure(test.info()).catch(() => undefined)
      throw error
    } finally {
      observer.dispose()
    }
    await grant.click()
    const chips = page.getByRole('region', { name: '이 대화에서 허용한 도구' })
    await expect(chips).toContainText('파일 쓰기', SLOW)
    await expect(chips).not.toContainText('write_file')
    const [resumed] = await Promise.all([
      page.waitForResponse((response) =>
        Boolean(readAgUiRunInput(response.request(), conversation.id)?.resume?.length),
      ),
      page.getByTestId('approval-approve-button').last().click(),
    ])
    const resumedRunId = await acceptedPhysicalRun(request, resumed)
    await expect(page.getByText('승인됨').last()).toBeVisible(SLOW)
    await errors.expectCompletedStream(resumed.request())
    await expect.poll(() => toolResults(request, conversation.id), SLOW).toBe(1)
    await activeRunIdle(request, conversation.id)

    const preview = page.locator('[data-slot="chat-right-rail"]').filter({
      has: page.getByRole('heading', { name: 'e2e-runtime-policy-artifact.md', exact: true }),
    })
    if (!(await preview.isVisible())) {
      await page.getByRole('button', { name: /파일 패널|Artifacts/ }).click()
      const document = page
        .locator('[data-slot="chat-right-rail"]')
        .getByRole('button')
        .filter({ has: page.getByText('e2e-runtime-policy-artifact.md', { exact: true }) })
        .last()
      await expect(document).toBeVisible(SLOW)
      await document.click()
    }
    await expect(preview).toBeVisible(SLOW)
    await preview.getByRole('button', { name: '패널 닫기', exact: true }).click()
    await expect(preview).toBeHidden()
    await composer.fill(ASK + ' SECOND')
    await expect(send).toBeEnabled(SLOW)
    const next = await waitForAgUiStart(page, () => composer.press('Enter'), conversation.id)
    expect(next.runId).not.toBe(resumedRunId)
    expect(readAgUiRunInput(next.request, conversation.id)?.forwardedProps).not.toHaveProperty(
      'moldy.resourceContext',
    )
    await errors.expectCompletedStream(next.request)
    await expect.poll(() => toolResults(request, conversation.id), SLOW).toBe(2)
    await activeRunIdle(request, conversation.id)
    const pending = await getJson<{ items: { conversation_id: string | null }[] }>(
      request,
      `${API}/api/approvals?status=pending`,
    )
    expect(pending.items.filter((item) => item.conversation_id === conversation.id)).toEqual([])
    await expect(page.getByTestId('approval-approve-button')).toHaveCount(0)

    const grantsUrl = `${API}/api/conversations/${conversation.id}/tool-grants`
    const [revoked] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.request().method() === 'DELETE' &&
          response.url() === `${grantsUrl}/builtin%3Awrite_file`,
      ),
      chips.getByRole('button', { name: '파일 쓰기 허용 철회' }).click(),
    ])
    expect(revoked.status()).toBe(204)
    await expect(chips).toHaveCount(0, SLOW)
    expect(await getJson<unknown[]>(request, grantsUrl)).toEqual([])
    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('the settings panel switches chat to auto, and a skill keeps asking', async ({
    page,
    request,
  }) => {
    for (const { id, tool, chat, workflow } of [
      { id: writerId, tool: '파일 쓰기', chat: '자동', workflow: '기존 파일만 묻기' },
      { id: agentId, tool: '스킬 실행', chat: '묻기', workflow: '묻기' },
    ]) {
      await page.goto(`/agents/${id}/settings`)
      await page.getByRole('tab', { name: '설정', exact: true }).click()
      const panel = page.locator('section[aria-labelledby="tool-approval-title"]')
      await expect(panel).toBeVisible(SLOW)
      const effective = panel.getByRole('list', { name: `${tool} 실제 적용` })
      await expect(effective).toContainText('채팅 · 묻기', SLOW)
      await panel.getByLabel('채팅').selectOption('auto')
      const form = page.locator('fieldset').filter({ has: panel })
      const [saved] = await Promise.all([
        page.waitForResponse(
          (r) =>
            r.request().method() === 'PATCH' && r.url() === `${API}/api/agents/${id}/tool-approval`,
        ),
        form.getByRole('button', { name: '승인 설정 저장', exact: true }).click(),
      ])
      expect(saved.ok()).toBe(true)
      await expect(form.getByText('승인 설정을 저장했습니다.')).toBeVisible(SLOW)
      await expect(effective).toContainText(`채팅 · ${chat}`, SLOW)
      await expect(effective).toContainText(`워크플로 · ${workflow}`)

      const view = await getJson<{ settings: { paths?: Record<string, string> } | null }>(
        request,
        `${API}/api/agents/${id}/tool-approval`,
      )
      expect(view.settings?.paths?.chat).toBe('auto')
    }
    await expect(
      page
        .locator('section[aria-labelledby="tool-approval-title"]')
        .getByText('3등급 도구는 실행할 때마다 승인이 필요합니다.')
        .first(),
    ).toBeVisible()
  })
})
