import { readOwnedChatMessages, resultsForStoredToolCall } from './helpers/chat-history-evidence'
import { createInspectedSkill } from './helpers/skill-intake'
import { test, expect } from './fixtures'
import type { APIRequestContext } from '@playwright/test'
import { readAgUiRunInput } from './helpers/ag-ui-run-receipt'

const API =
  process.env.E2E_API_BASE_URL ?? `http://localhost:${process.env.E2E_BACKEND_PORT ?? '8001'}`
const EMAIL = process.env.E2E_USER_EMAIL ?? process.env.E2E_EMAIL ?? 'playwright-e2e@moldy.dev'
const PASSWORD =
  process.env.E2E_USER_PASSWORD ?? process.env.E2E_PASSWORD ?? 'correct horse battery staple 42'

async function login(request: APIRequestContext): Promise<Record<string, string>> {
  const res = await request.post(`${API}/api/auth/login`, {
    data: { email: EMAIL, password: PASSWORD },
  })
  expect(res.ok()).toBeTruthy()
  return { 'X-CSRF-Token': (await res.json()).csrf_token as string }
}

test.describe('skill builder chat', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  let csrf: Record<string, string>
  let sessionId: string
  let conversationId: string

  test.beforeAll(async ({ request }) => {
    csrf = await login(request)
    const res = await request.post(`${API}/api/skill-builder`, {
      headers: csrf,
      data: { mode: 'create', user_request: 'E2E 회의록 스킬을 만들어줘' },
    })
    expect(res.ok(), `start v2 → ${res.status()}`).toBeTruthy()
    const session = (await res.json()) as {
      id: string
      conversation_id: string | null
      agent_id: string | null
    }
    expect(session.conversation_id).toBeTruthy()
    expect(session.agent_id).toBeTruthy()
    sessionId = session.id
    conversationId = session.conversation_id as string
  })

  test('multiturn draft edit → validate → consent-gated test → finalize → reload replay', async ({
    page,
    request,
  }) => {
    test.setTimeout(240_000)
    const automaticPrompt = 'E2E 회의록 스킬을 만들어줘'
    const [firstTurn] = await Promise.all([
      page.waitForResponse(
        (response) => {
          const input = readAgUiRunInput(response.request(), conversationId)
          return input?.messages.at(-1)?.content === automaticPrompt
        },
        { timeout: 90_000 },
      ),
      page.goto(`/skills/builder/${sessionId}`, {
        waitUntil: 'domcontentloaded',
        timeout: 120_000,
      }),
    ])
    expect(firstTurn.ok()).toBe(true)
    expect(await firstTurn.headerValue('content-type')).toContain('text/event-stream')

    await expect(page.getByTestId('skill-builder-rail')).toBeVisible({ timeout: 60_000 })
    const composer = page.locator('textarea[data-moldy-composer-input="true"]:visible').last()
    await expect(composer).toBeVisible({ timeout: 60_000 })

    const autoSentBubble = page
      .locator('[data-moldy-message-id]')
      .filter({ hasText: automaticPrompt })
    await expect(autoSentBubble.first()).toBeVisible({ timeout: 45_000 })
    await expect(page.getByText('E2E scripted document model is ready.').last()).toBeVisible({
      timeout: 45_000,
    })

    const sendMessage = async (text: string) => {
      const currentComposer = page
        .locator('textarea[data-moldy-composer-input="true"]:visible')
        .last()
      const sendButton = page.getByRole('button', { name: '전송' }).last()
      await expect(currentComposer).toBeVisible({ timeout: 45_000 })
      await expect(currentComposer).toBeEnabled({ timeout: 45_000 })
      await expect(sendButton).toBeVisible({ timeout: 45_000 })
      await currentComposer.fill(text)
      await expect(currentComposer).toHaveValue(text)
      await expect(sendButton).toBeEnabled({ timeout: 45_000 })
      const [submitted] = await Promise.all([
        page.waitForResponse((response) => {
          const input = readAgUiRunInput(response.request(), conversationId)
          return input?.messages.at(-1)?.content === text
        }),
        currentComposer.press('Enter'),
      ])
      expect(submitted.ok()).toBe(true)
      expect(await submitted.headerValue('content-type')).toContain('text/event-stream')
      await expect(currentComposer).toHaveValue('', { timeout: 10_000 })
    }

    const approve = async () => {
      const [resumed] = await Promise.all([
        page.waitForResponse((response) =>
          Boolean(readAgUiRunInput(response.request(), conversationId)?.resume?.length),
        ),
        page.getByTestId('approval-approve-button').last().click(),
      ])
      expect(resumed.ok()).toBe(true)
      expect(await resumed.headerValue('content-type')).toContain('text/event-stream')
      await expect(page.getByText('승인 응답을 전송하지 못했습니다. 다시 시도하세요.')).toHaveCount(
        0,
      )
    }

    await sendMessage(`E2E_SKILL_BUILDER_WRITE /skill-drafts/${sessionId}`)
    const group = page.getByRole('group', { name: '도구 사용 승인이 필요합니다', exact: true })
    await expect(group.getByText('파일 쓰기', { exact: true })).toHaveCount(2, { timeout: 45000 })
    await expect(group.getByText('SKILL.md', { exact: true })).toBeVisible()
    await group.getByRole('button', { name: '모두 승인', exact: true }).click()
    await expect(group.getByText('hello.py', { exact: true })).toBeVisible()
    await group.getByRole('button', { name: '결정 보내기', exact: true }).click()
    await expect(page.getByText('드래프트 파일을 작성했습니다').last()).toBeVisible({
      timeout: 45_000,
    })

    await sendMessage('E2E_SKILL_BUILDER_VALIDATE')
    await expect(page.getByText('드래프트 검증을 실행했습니다').last()).toBeVisible({
      timeout: 45_000,
    })
    const rail = page.getByTestId('skill-builder-rail')
    await expect(rail.getByTestId('builder-draft-files')).toBeVisible({ timeout: 30_000 })
    await expect(rail.getByText('SKILL.md').first()).toBeVisible()
    await expect(rail.getByTestId('builder-status-rows')).toBeVisible({ timeout: 15_000 })
    await expect(rail.getByTestId('builder-runtime-chips')).toBeVisible({ timeout: 15_000 })

    await page.getByTestId('builder-open-source').click()
    await expect(rail.getByTestId('builder-source-pane')).toBeVisible({ timeout: 15_000 })
    await expect(rail.getByTestId('builder-source-viewer')).toContainText('e2e-notes', {
      timeout: 30_000,
    })
    await page.getByTestId('builder-open-source').click()
    await expect(rail.getByTestId('builder-status-rows')).toBeVisible({ timeout: 15_000 })

    await sendMessage('E2E_SKILL_BUILDER_TEST run=1')
    await expect(
      page
        .getByRole('group', { name: '도구 사용 승인이 필요합니다', exact: true })
        .getByText('스킬 초안 시험 실행', { exact: true }),
    ).toBeVisible({ timeout: 45_000 })
    const consent = page.getByTestId('approval-session-consent').last()
    await expect(consent).toBeVisible()
    await consent.check()
    await approve()
    await expect(page.getByText('검사 전에는 초안을 시험 실행할 수 없습니다.').last()).toBeVisible({
      timeout: 60_000,
    })

    await sendMessage('E2E_SKILL_BUILDER_RETEST run=2')
    await expect(group.getByText('스킬 초안 시험 실행', { exact: true })).toBeVisible({
      timeout: 45000,
    })
    await approve()
    await expect(page.getByText('검사 전에는 초안을 시험 실행할 수 없습니다.').nth(1)).toBeVisible({
      timeout: 60_000,
    })
    await expect(page.getByText('승인이 필요합니다')).toHaveCount(0)

    const history = await readOwnedChatMessages(request, conversationId)
    for (const id of ['call_e2e_sb_test', 'call_e2e_sb_retest']) {
      expect(resultsForStoredToolCall(history, id).join(' ')).toContain('test_approval_required')
    }
    await sendMessage('E2E_SKILL_BUILDER_FINALIZE')
    const approval = page.getByRole('group', { name: '도구 사용 승인이 필요합니다', exact: true })
    await expect(approval.getByText('스킬 저장', { exact: true })).toBeVisible({ timeout: 45_000 })
    await expect(page.getByTestId('approval-session-consent')).toHaveCount(0)
    await expect(page.getByText(/승인 대기 \d+건/)).toHaveCount(0)
    await approve()
    await expect(page.getByText('저장 전 스킬 검사를 요청했습니다.').last()).toBeVisible({
      timeout: 60_000,
    })
    const submitted = resultsForStoredToolCall(
      await readOwnedChatMessages(request, conversationId),
      'call_e2e_sb_finalize',
    )
    const intake = JSON.parse(submitted[0]) as { intake_id: string }
    expect(intake.intake_id).toBeTruthy()
    await page.goto('/skills')
    const section = page.locator('section').filter({ hasText: 'e2e-notes' }).last()
    await expect(section.getByRole('status')).toContainText('검사 완료', { timeout: 45000 })
    if (await section.getByRole('checkbox').count()) await section.getByRole('checkbox').check()
    const [saved] = await Promise.all([
      page.waitForResponse(
        (r) =>
          r.url().endsWith('/api/skill-intakes/' + intake.intake_id + '/commit') &&
          r.request().method() === 'POST',
      ),
      section.getByRole('button', { name: /^(이 버전 설치|확인 후 설치)$/ }).click(),
    ])
    expect(saved.ok()).toBe(true)
    const committed = (await saved.json()) as { skill_id: string }
    expect(committed.skill_id).toBeTruthy()
    await page.goto('/skills/builder/' + sessionId)
    await expect(page.getByTestId('builder-completed-banner')).toBeVisible({ timeout: 30_000 })

    const skills = (await (await request.get(`${API}/api/skills`)).json()) as {
      slug: string
      kind: string
    }[]
    expect(skills.some((s) => s.slug.startsWith('e2e-notes') && s.kind === 'package')).toBe(true)
    const session = (await (await request.get(`${API}/api/skill-builder/${sessionId}`)).json()) as {
      status: string
      finalized_skill_id: string | null
    }
    expect(session.status).toBe('completed')
    expect(session.finalized_skill_id).toBe(committed.skill_id)

    await page.reload({ waitUntil: 'domcontentloaded' })
    await expect(page.getByTestId('skill-builder-rail')).toBeVisible({ timeout: 60_000 })
    await expect(page.getByTestId('builder-draft-files')).toBeVisible({ timeout: 30_000 })
    await expect(page.getByTestId('builder-completed-banner')).toBeVisible({ timeout: 30_000 })
    await expect(page.locator('body')).not.toContainText('<redacted>')
    await expect(page.getByText('E2E_SKILL_BUILDER_VALIDATE').first()).toBeVisible({
      timeout: 30_000,
    })
    await expect(page.getByText('저장 전 스킬 검사를 요청했습니다.').first()).toBeVisible({
      timeout: 30_000,
    })
    const earlier = page.getByRole('button', { name: '이전 메시지 불러오기', exact: true })
    if (await earlier.isVisible()) await earlier.click()
    await expect(autoSentBubble).toHaveCount(1)
    const restored = await readOwnedChatMessages(request, conversationId)
    expect(restored.filter((m) => m.content === automaticPrompt)).toHaveLength(1)

    const agents = (await (await request.get(`${API}/api/agents`)).json()) as { id: string }[]
    const conversations = (await (
      await request.get(`${API}/api/conversations/page?limit=50`)
    ).json()) as { items: { id: string }[] }
    expect(conversations.items.map((c) => c.id)).not.toContain(conversationId)
    expect(agents.map((a) => a.id)).not.toContain(
      (await (await request.get(`${API}/api/skill-builder/${sessionId}`)).json()).agent_id,
    )
  })

  test('finalize conflict — source skill changed mid-session, agent explains (§2-3)', async ({
    page,
    request,
  }) => {
    test.setTimeout(180_000)
    const csrfLocal = await login(request)
    const name = `e2e-conflict-${Date.now()}`
    const skill = await createInspectedSkill(request, csrfLocal, 'text', {
      name,
      content: `---\nname: ${name}\ndescription: "Use when testing conflicts."\n---\n\noriginal\n`,
    })

    const sessionRes = await request.post(`${API}/api/skill-builder`, {
      headers: csrfLocal,
      data: { mode: 'improve', user_request: '이 스킬 개선해줘', source_skill_id: skill.id },
    })
    expect(sessionRes.ok(), `improve start → ${sessionRes.status()}`).toBeTruthy()
    const improveSession = (await sessionRes.json()) as { id: string; conversation_id: string }

    const putRes = await request.put(`${API}/api/skills/${skill.id}/content`, {
      headers: csrfLocal,
      data: {
        content:
          '---\nname: e2e-conflict\ndescription: "Use when testing conflicts."\n---\n\nchanged outside the session\n',
      },
    })
    expect(putRes.ok(), `mutate source → ${putRes.status()}`).toBeTruthy()
    const mutatedHash = ((await putRes.json()) as { content_hash: string }).content_hash

    await page.goto(`/skills/builder/${improveSession.id}`, {
      waitUntil: 'domcontentloaded',
      timeout: 120_000,
    })
    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
    await expect(composer).toBeVisible({ timeout: 60_000 })
    await expect(
      page.locator('[data-moldy-message-id]').filter({ hasText: '이 스킬 개선해줘' }).first(),
    ).toBeVisible({ timeout: 45_000 })
    await expect(page.getByText('E2E scripted document model is ready.').last()).toBeVisible({
      timeout: 45_000,
    })
    await composer.fill('E2E_SKILL_BUILDER_FINALIZE_CONFLICT')
    await composer.press('Enter')
    await expect(composer).toHaveValue('', { timeout: 10_000 })
    const approval = page.getByRole('group', { name: '도구 사용 승인이 필요합니다', exact: true })
    await expect(approval.getByText('스킬 저장', { exact: true })).toBeVisible({ timeout: 45_000 })
    await page.getByTestId('approval-approve-button').last().click()
    await expect(page.getByText('원본 스킬이 세션 시작 후 변경되어').last()).toBeVisible({
      timeout: 60_000,
    })

    const conflict = await readOwnedChatMessages(request, improveSession.conversation_id)
    expect(resultsForStoredToolCall(conflict, 'call_e2e_sb_finalize_conflict').join(' ')).toContain(
      'SOURCE_SKILL_CHANGED',
    )
    const after = (await (
      await request.get(`${API}/api/skill-builder/${improveSession.id}`)
    ).json()) as { status: string; finalized_skill_id: string | null }
    expect(after.status).not.toBe('completed')
    expect(after.finalized_skill_id).toBeNull()
    const skillAfter = (await (await request.get(`${API}/api/skills/${skill.id}`)).json()) as {
      content_hash: string
    }
    expect(skillAfter.content_hash).toBe(mutatedHash)
  })
})
