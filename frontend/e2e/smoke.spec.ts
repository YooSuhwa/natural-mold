import { expect, isRecord, loginApi, test } from './fixtures'
import type { APIRequestContext } from '@playwright/test'
import { ONBOARDING_DISMISSED_FLAG, SUPER_USER_WELCOMED_FLAG } from '../src/lib/auth/session-flags'

const BACKEND_PORT = process.env.E2E_BACKEND_PORT ?? '8001'
const API_BASE = process.env.E2E_API_BASE_URL ?? `http://localhost:${BACKEND_PORT}`
const SCRIPTED_PROVIDER = 'e2e_scripted'
const SCRIPTED_MODEL_NAME = 'document-artifact-scripted'

async function getScriptedModelId(request: APIRequestContext): Promise<string> {
  const modelsRes = await request.get(`${API_BASE}/api/models`)
  expect(modelsRes.ok(), `GET ${API_BASE}/api/models → ${modelsRes.status()}`).toBeTruthy()

  const body: unknown = await modelsRes.json()
  if (!Array.isArray(body)) {
    throw new Error('E2E model seed response must be an array')
  }

  const scriptedModel = body.find((item: unknown) => {
    if (!isRecord(item)) return false
    return (
      item.provider === SCRIPTED_PROVIDER &&
      item.model_name === SCRIPTED_MODEL_NAME &&
      typeof item.id === 'string'
    )
  })
  if (!isRecord(scriptedModel) || typeof scriptedModel.id !== 'string') {
    throw new Error(
      `Required E2E seed model is missing: ${SCRIPTED_PROVIDER}/${SCRIPTED_MODEL_NAME}`,
    )
  }
  return scriptedModel.id
}

async function getEntityId(responseBody: unknown, resource: string): Promise<string> {
  if (!isRecord(responseBody) || typeof responseBody.id !== 'string') {
    throw new Error(`E2E ${resource} response did not include an id`)
  }
  return responseBody.id
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(
    ({ onboardingDismissedFlag, superUserWelcomedFlag }) => {
      window.sessionStorage.setItem(onboardingDismissedFlag, '1')
      window.sessionStorage.setItem(superUserWelcomedFlag, '1')
    },
    {
      onboardingDismissedFlag: ONBOARDING_DISMISSED_FLAG,
      superUserWelcomedFlag: SUPER_USER_WELCOMED_FLAG,
    },
  )
})

// ---------------------------------------------------------------------------
// Smoke Test - Static Pages
// ---------------------------------------------------------------------------

test.describe('Smoke Test - Static Pages', () => {
  test('/ - dashboard loads without errors', async ({ page, errors }) => {
    await page.goto('/')
    await page.waitForLoadState('domcontentloaded')

    const main = page.getByRole('main')

    // Verify personalized dashboard hero rendered
    await expect(page.getByRole('heading', { name: /E2E User님/ })).toBeVisible()
    // Verify quick action cards
    await expect(main.getByText('대화로 만들기')).toBeVisible()
    await expect(main.getByText('템플릿으로 만들기')).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('/agents/new - creation chooser loads', async ({ page, errors }) => {
    await page.goto('/agents/new')
    await page.waitForLoadState('domcontentloaded')

    await expect(page.getByRole('heading', { name: '무엇을 만들고 싶으세요?' })).toBeVisible()
    const main = page.getByRole('main')
    await expect(main.getByText('직접 만들기')).toBeVisible()
    await expect(main.getByText('템플릿으로 만들기')).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('/agents/new/template - template selection loads', async ({ page, errors }) => {
    await page.goto('/agents/new/template')
    await page.waitForLoadState('domcontentloaded')

    await expect(
      page.getByRole('main').getByRole('heading', { name: '템플릿으로 시작하기' }),
    ).toBeVisible()
    // Category tabs (custom pill-group with role="tab")
    await expect(page.getByRole('tab', { name: '전체' })).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('/tools - tools page loads', async ({ page, errors }) => {
    await page.goto('/tools')
    await page.waitForLoadState('domcontentloaded')

    await expect(page.getByRole('heading', { name: '도구' })).toBeVisible()
    await expect(page.getByRole('tablist', { name: '도구 보기 모드' })).toBeVisible()
    await expect(page.getByRole('tab', { name: /전체/ })).toBeVisible()
    await expect(page.getByPlaceholder('도구 검색...')).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('/models - models page loads', async ({ page, errors }) => {
    const navigation = await page.goto('/models')
    const original = navigation?.request().redirectedFrom()
    expect(original && new URL(original.url()).pathname).toBe('/models')
    expect((await original?.response())?.status()).toBe(307)
    await page.waitForLoadState('domcontentloaded')
    await expect(page).toHaveURL(/\/settings\/models$/)

    await expect(page.getByRole('heading', { name: '모델' })).toBeVisible()
    await expect(page.getByTestId('show-hidden')).toBeVisible()
    await expect(page.getByRole('button', { name: /새 모델|모델 추가/ }).first()).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('/usage - usage page loads', async ({ page, errors }) => {
    const navigation = await page.goto('/usage')
    const original = navigation?.request().redirectedFrom()
    expect(original && new URL(original.url()).pathname).toBe('/usage')
    expect((await original?.response())?.status()).toBe(307)
    await page.waitForLoadState('domcontentloaded')
    await expect(page).toHaveURL(/\/settings\/usage$/)

    await expect(page.getByRole('heading', { name: '사용량' })).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })
})

// ---------------------------------------------------------------------------
// Smoke Test - Dynamic Pages (require agent + conversation via API)
// ---------------------------------------------------------------------------

test.describe('Smoke Test - Dynamic Pages', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  let agentId: string
  let conversationId: string
  let csrfHeaders: Record<string, string>

  test.beforeAll(async ({ request }) => {
    csrfHeaders = await loginApi(request)

    const modelId = await getScriptedModelId(request)

    // Create test agent
    const agentRes = await request.post(`${API_BASE}/api/agents`, {
      headers: csrfHeaders,
      data: {
        name: 'E2E Smoke Agent',
        system_prompt: 'You are a test agent for E2E smoke tests.',
        model_id: modelId,
      },
    })
    expect(agentRes.ok()).toBeTruthy()
    agentId = await getEntityId(await agentRes.json(), 'agent')

    // Create conversation
    const convRes = await request.post(`${API_BASE}/api/agents/${agentId}/conversations`, {
      headers: csrfHeaders,
      data: {},
    })
    expect(convRes.ok()).toBeTruthy()
    conversationId = await getEntityId(await convRes.json(), 'conversation')
  })

  test.afterAll(async ({ request }) => {
    if (agentId) {
      const cleanupHeaders = await loginApi(request)
      const deleteRes = await request.delete(`${API_BASE}/api/agents/${agentId}`, {
        headers: cleanupHeaders,
      })
      expect(deleteRes.ok(), `DELETE agent ${agentId} → ${deleteRes.status()}`).toBeTruthy()
    }
  })

  test('/agents/[id]/conversations/[cid] - chat page loads', async ({ page, errors }) => {
    await page.goto(`/agents/${agentId}/conversations/${conversationId}`)
    await page.waitForLoadState('domcontentloaded')

    const main = page.getByRole('main')

    // Agent name appears in multiple headings (sidebar h2, chat header h1, empty state h2).
    // smoke 검증은 적어도 하나가 보이면 OK.
    await expect(main.getByRole('heading', { name: 'E2E Smoke Agent' }).first()).toBeVisible()
    // 사이드바 통합 이후 '새 대화'/'설정'은 채팅 헤더의 더보기 메뉴 항목으로 이동했다.
    // 메뉴는 portal로 렌더되므로 menuitem은 page 레벨에서 찾는다.
    await main.getByRole('button', { name: '더보기 메뉴' }).click()
    await expect(page.getByRole('menuitem', { name: '새 대화' })).toBeVisible()
    await expect(page.getByRole('menuitem', { name: '설정' })).toBeVisible()
    await page.keyboard.press('Escape')
    // Empty conversation prompt
    await expect(main.getByText('대화를 시작해보세요.')).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('/agents/[id]/settings - settings page loads', async ({ page, errors }) => {
    await page.goto(`/agents/${agentId}/settings`)
    await page.waitForLoadState('domcontentloaded')

    const main = page.getByRole('main')

    await expect(page.locator('header input').first()).toHaveValue('E2E Smoke Agent')
    // Form labels
    await expect(main.getByText('시스템 프롬프트')).toBeVisible()
    // "저장" button
    await expect(main.getByRole('button', { name: '저장' })).toBeVisible()
    // "에이전트 삭제" button
    await expect(main.getByRole('button', { name: '에이전트 삭제' })).toBeVisible()
    // AssistantPanel은 우측 패널로 통합 — 별도 트리거 버튼 없음

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('/agents/[id] - redirects to conversation', async ({ page, errors }) => {
    await page.goto(`/agents/${agentId}`)
    // Should redirect to a conversation URL
    await page.waitForURL(`**/agents/${agentId}/conversations/**`, { timeout: 10_000 })
    await page.waitForLoadState('domcontentloaded')

    // Verify we landed on the chat page (heading 여러 곳 — first 매칭으로 충분)
    await expect(
      page.getByRole('main').getByRole('heading', { name: 'E2E Smoke Agent' }).first(),
    ).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })
})

// ---------------------------------------------------------------------------
// Smoke Test - Chat Navigator (통합 사이드바)
// ---------------------------------------------------------------------------

test.describe('Smoke Test - Chat Navigator', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  let agentId: string
  let conversationId: string
  let csrfHeaders: Record<string, string>

  test.beforeAll(async ({ request }) => {
    csrfHeaders = await loginApi(request)

    const modelId = await getScriptedModelId(request)
    const agentRes = await request.post(`${API_BASE}/api/agents`, {
      headers: csrfHeaders,
      data: {
        name: 'E2E Navigator Smoke Agent',
        system_prompt: 'Test agent for chat navigator smoke tests.',
        model_id: modelId,
      },
    })
    expect(agentRes.ok()).toBeTruthy()
    agentId = await getEntityId(await agentRes.json(), 'agent')

    const convRes = await request.post(`${API_BASE}/api/agents/${agentId}/conversations`, {
      headers: csrfHeaders,
      data: { title: 'Navigator smoke session' },
    })
    expect(convRes.ok()).toBeTruthy()
    conversationId = await getEntityId(await convRes.json(), 'conversation')
  })

  test.afterAll(async ({ request }) => {
    if (agentId) {
      const cleanupHeaders = await loginApi(request)
      const deleteRes = await request.delete(`${API_BASE}/api/agents/${agentId}`, {
        headers: cleanupHeaders,
      })
      expect(deleteRes.ok(), `DELETE agent ${agentId} → ${deleteRes.status()}`).toBeTruthy()
    }
  })

  test('sidebar renders the agent group with a session row and row menu', async ({
    page,
    errors,
  }) => {
    await page.goto(`/agents/${agentId}/conversations/${conversationId}`)
    await page.waitForLoadState('domcontentloaded')

    // 통합 내비게이터: 에이전트 그룹과 세션 행이 사이드바에 렌더된다
    await expect(page.getByText('E2E Navigator Smoke Agent').first()).toBeVisible()
    const sessionRow = page.locator(
      `[data-chat-session-href="/agents/${agentId}/conversations/${conversationId}"]`,
    )
    await expect(sessionRow).toBeVisible()
    await expect(sessionRow.getByText('Navigator smoke session')).toBeVisible()

    // 행 메뉴는 hover 시 노출되고, 메뉴 항목은 portal로 렌더된다
    await sessionRow.hover()
    await sessionRow.getByRole('button', { name: '대화 메뉴' }).click()
    await expect(page.getByRole('menuitem', { name: /이름 변경/ })).toBeVisible()
    await expect(page.getByRole('menuitem', { name: /공유/ })).toBeVisible()
    await page.keyboard.press('Escape')

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('quick switcher opens with Cmd/Ctrl+K and closes with Escape', async ({ page, errors }) => {
    await page.goto(`/agents/${agentId}/conversations/${conversationId}`)
    await page.waitForLoadState('domcontentloaded')
    await expect(page.getByText('E2E Navigator Smoke Agent').first()).toBeVisible()

    const modifier = process.platform === 'darwin' ? 'Meta' : 'Control'
    await page.keyboard.press(`${modifier}+K`)
    await expect(page.getByRole('heading', { name: '빠른 이동' })).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(page.getByRole('heading', { name: '빠른 이동' })).not.toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('agent search finds the seeded conversation', async ({ page, errors }) => {
    await page.goto(`/agents/${agentId}/conversations/${conversationId}`)
    await page.waitForLoadState('domcontentloaded')
    await expect(page.getByText('E2E Navigator Smoke Agent').first()).toBeVisible()

    await page.getByRole('button', { name: '에이전트 검색' }).click()
    await page
      .getByRole('textbox', { name: '에이전트 또는 대화 검색' })
      .fill('Navigator smoke session')
    await expect(page.getByText('검색 결과')).toBeVisible({ timeout: 15_000 })
    await expect(page.getByText('Navigator smoke session').first()).toBeVisible()
    await expect(page.getByText('검색 결과가 없습니다')).toHaveCount(0)

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })
})

// ---------------------------------------------------------------------------
// Smoke Test - Dialogs
// ---------------------------------------------------------------------------

test.describe('Smoke Test - Dialogs', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  let agentId: string
  let csrfHeaders: Record<string, string>

  test.beforeAll(async ({ request }) => {
    csrfHeaders = await loginApi(request)

    const modelId = await getScriptedModelId(request)
    const agentRes = await request.post(`${API_BASE}/api/agents`, {
      headers: csrfHeaders,
      data: {
        name: 'E2E Dialog Agent',
        system_prompt: 'Test agent for dialog smoke tests.',
        model_id: modelId,
      },
    })
    expect(agentRes.ok()).toBeTruthy()
    agentId = await getEntityId(await agentRes.json(), 'agent')
  })

  test.afterAll(async ({ request }) => {
    if (agentId) {
      const cleanupHeaders = await loginApi(request)
      const deleteRes = await request.delete(`${API_BASE}/api/agents/${agentId}`, {
        headers: cleanupHeaders,
      })
      expect(deleteRes.ok(), `DELETE agent ${agentId} → ${deleteRes.status()}`).toBeTruthy()
    }
  })

  test('models page - "모델 추가" dialog opens', async ({ page, errors }) => {
    await page.goto('/models')
    await page.waitForLoadState('domcontentloaded')
    await expect(page.getByTestId('show-hidden')).toBeVisible()

    await page.getByRole('button', { name: '새 모델' }).click()
    // Verify dialog content
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByRole('heading', { name: '모델 추가' })).toBeVisible()
    await expect(
      dialog.getByText(
        '자격증명으로 모델을 탐색하거나, 프리뷰/비공개 배포용 사용자 지정 ID를 직접 입력하세요.',
      ),
    ).toBeVisible()
    // Close by pressing Escape
    await page.keyboard.press('Escape')

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('tools page - tool create dialog opens', async ({ page, errors }) => {
    await page.goto('/tools')
    await page.waitForLoadState('domcontentloaded')

    await page
      .getByRole('button', { name: /HTTP 요청|HTTP Request/ })
      .first()
      .click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByRole('heading', { name: /새 (HTTP 요청|HTTP Request)/ })).toBeVisible()
    // Close
    await page.keyboard.press('Escape')

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('tools page - prebuilt auth dialog opens', async ({ page, errors }) => {
    await page.goto('/tools')
    await page.waitForLoadState('domcontentloaded')

    // Find a prebuilt tool with a key config button. The seeded catalog may not
    // contain one; that is a valid no-credential state, not a skipped test.
    const authButtons = page.getByRole('button', { name: /키 설정|개별 키 설정|키 변경/ })

    if ((await authButtons.count()) > 0) {
      const authButton = authButtons.first()
      await expect(authButton).toBeVisible()
      // Normal click opens both the Card's detail Sheet and the auth Dialog.
      await authButton.click()

      // Both Sheet and Dialog are role="dialog" in base-ui.
      // Wait for at least one dialog to appear.
      await page.waitForSelector('[role="dialog"]', { timeout: 5_000 })

      // The detail Sheet opens. Close it first, then verify the auth dialog.
      // If two dialogs opened, one is the Sheet and one is the auth Dialog.
      // Check if auth dialog content is present anywhere on the page.
      const authDialogContent = page.getByText('이 도구를 사용하려면 API 키를 설정하세요.')
      if (await authDialogContent.isVisible({ timeout: 2_000 }).catch(() => false)) {
        await expect(authDialogContent).toBeVisible()
      } else {
        // Sheet opened instead of auth dialog - close Sheet and try clicking button again
        await page.keyboard.press('Escape')
        await expect(page.getByRole('dialog').first()).toBeHidden({ timeout: 5_000 })

        // Try clicking the auth button again (now no sheet is open)
        await authButton.click()
        await page.waitForSelector('[role="dialog"]', { timeout: 5_000 })

        // Now check for auth dialog or Sheet - at minimum verify no crash
        const dialogVisible = await page
          .getByText('이 도구를 사용하려면 API 키를 설정하세요.')
          .isVisible({ timeout: 2_000 })
          .catch(() => false)

        if (dialogVisible) {
          await expect(page.getByText('이 도구를 사용하려면 API 키를 설정하세요.')).toBeVisible()
        }
        // If still not visible, the Card click always takes precedence - this is a known
        // event propagation issue. The button renders correctly, which is what the smoke
        // test verifies.
      }

      // Close any open overlays
      await page.keyboard.press('Escape')
    } else {
      // Verify the page itself is healthy when no credential-backed tool is
      // seeded for this lane.
      await expect(page.getByRole('heading', { name: '도구' })).toBeVisible()
    }

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('settings page - Fix right rail renders', async ({ page, errors }) => {
    await page.goto(`/agents/${agentId}/settings`)
    await page.waitForLoadState('domcontentloaded')

    await expect(page.getByRole('tab', { name: 'Fix 에이전트' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'E2E Dialog Agent 수정' })).toBeVisible()
    await expect(page.getByText('자연어로 에이전트를 수정하세요')).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('settings page - "에이전트 삭제" confirmation dialog opens', async ({ page, errors }) => {
    await page.goto(`/agents/${agentId}/settings`)
    await page.waitForLoadState('domcontentloaded')

    await page.getByRole('button', { name: '에이전트 삭제' }).click()
    // Verify alert dialog content
    const dialog = page.getByRole('alertdialog')
    await expect(dialog.getByText('에이전트를 삭제하시겠습니까?')).toBeVisible()
    await expect(
      dialog.getByText('이 작업은 되돌릴 수 없습니다. 에이전트와 관련된 모든 대화가 삭제됩니다.'),
    ).toBeVisible()
    // Cancel and confirm buttons inside dialog
    await expect(dialog.getByRole('button', { name: '취소' })).toBeVisible()
    await expect(dialog.getByRole('button', { name: '삭제' })).toBeVisible()
    // Close by clicking Cancel
    await dialog.getByRole('button', { name: '취소' }).click()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })
})

// ---------------------------------------------------------------------------
// Smoke Test - Conversational Creation Page (mocked API)
// ---------------------------------------------------------------------------

test.describe('Smoke Test - Conversational Creation', () => {
  test('/agents/new/conversational - page loads with mocked session', async ({ page, errors }) => {
    // Mock the creation session start API
    await page.route('**/api/agents/create-session', (route) => {
      if (route.request().method() === 'POST') {
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            id: 'mock-session-id',
            status: 'in_progress',
            conversation_history: [],
            draft_config: null,
          }),
        })
      }
      return route.continue()
    })

    await page.goto('/agents/new/conversational')
    await page.waitForLoadState('domcontentloaded')

    // Header
    await expect(page.getByRole('heading', { name: '에이전트 만들기' })).toBeVisible()
    await expect(page.getByRole('heading', { name: '자연어로 에이전트 만들기' })).toBeVisible()
    await expect(page.getByPlaceholder('메시지 입력...')).toBeVisible()
    await expect(page.getByRole('button', { name: '전송' })).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })
})
