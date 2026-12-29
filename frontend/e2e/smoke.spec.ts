import type { APIRequestContext } from '@playwright/test'
import en from '../messages/en.json'
import { checkDesignSurface } from './helpers/design-baseline'
import { designPages } from './helpers/design-routes'
import { scriptedModelId } from './helpers/scripted-model'
import { E2E_USER_NAME, expect, isRecord, loginApi, test } from './fixtures'
import { openMainAgentsMenu, openMainConversation } from './helpers/open-main-conversation'
import { ONBOARDING_DISMISSED_FLAG, SUPER_USER_WELCOMED_FLAG } from '../src/lib/auth/session-flags'

const BACKEND_PORT = process.env.E2E_BACKEND_PORT ?? '8001'
const API_BASE = process.env.E2E_API_BASE_URL ?? `http://localhost:${BACKEND_PORT}`

async function getEntityId(responseBody: unknown, resource: string): Promise<string> {
  if (!isRecord(responseBody) || typeof responseBody.id !== 'string') {
    throw new Error(`E2E ${resource} response did not include an id`)
  }
  return responseBody.id
}

async function removeSmokeAgent(request: APIRequestContext, agentId: string) {
  if (!agentId) return
  const headers = await loginApi(request).catch(() => {
    throw new Error('임시 에이전트 삭제를 위한 재로그인에 실패했습니다.')
  })
  const response = await request
    .delete(`${API_BASE}/api/agents/${agentId}`, {
      headers: { ...headers, Connection: 'close' },
    })
    .catch(() => {
      throw new Error('임시 에이전트 삭제 요청의 응답을 받지 못했습니다.')
    })
  expect(response.ok(), `임시 에이전트 삭제 실패 (HTTP ${response.status()})`).toBeTruthy()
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

test.describe('Smoke Test - Static Pages', () => {
  for (const entry of designPages) {
    test(
      entry.route + ' retains accessible controls and readable type at 1440px and 320px',
      async ({ page }) => {
        await page.emulateMedia({ reducedMotion: 'reduce' })
        await checkDesignSurface(page, entry)
      },
    )
  }

  test('the first screen also works in English', async ({ page, context, baseURL, errors }) => {
    if (!baseURL) throw new Error('E2E base URL required')
    await context.addCookies([{ url: baseURL, name: 'moldy_locale', value: 'en' }])
    await page.goto('/')
    await expect(page.locator('html')).toHaveAttribute('lang', 'en')
    const heading = page.getByRole('main').getByRole('heading', { level: 1 })
    await expect(heading).toHaveText(en.moldyHome.main)
    await openMainAgentsMenu(page, en.moldyHome)

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('an unavailable public conversation has a single main region with a way home', async ({
    page,
  }) => {
    await page.goto('/shared/unavailable-example')
    const main = page.getByRole('main')
    await expect(main).toHaveCount(1)
    await expect(main.getByRole('heading', { level: 1 })).toBeVisible()
    await expect(main.getByRole('link')).toHaveAttribute('href', '/')
  })

  test('/ - dashboard loads without errors', async ({ page, errors }) => {
    await openMainConversation(page)
    const main = page.getByRole('main')
    const agents = await openMainAgentsMenu(page)
    await agents.click()
    await expect(page).toHaveURL('/agents')
    await expect(page.getByRole('heading', { name: `${E2E_USER_NAME}님` })).toBeVisible()
    if (process.env.PW_SKIP_BACKEND !== '1') {
      const organization = page
        .getByTestId('organization-switcher-current')
        .or(page.getByTestId('organization-switcher-trigger'))
      await expect(organization).toHaveCount(1)
      await expect(organization.getByText('제품기획팀', { exact: true })).toBeVisible()
      await expect(organization.getByText('몰디 컴퍼니', { exact: true })).toBeVisible()
    }

    for (const [name, href] of [
      ['대화로 만들기', '/agents/new'],
      ['직접 만들기', '/agents/new/manual'],
      ['템플릿으로 만들기', '/agents/new/template'],
    ]) {
      const link = main.getByRole('link', { name, exact: true })
      await expect(link).toBeVisible()
      await expect(link).toHaveAttribute('href', href)
    }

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

    await expect(page.getByRole('heading', { name: '사용량', exact: true })).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })
})

test.describe('Smoke Test - Dynamic Pages', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  let agentId: string
  let conversationId: string

  test.beforeAll(async ({ request }) => {
    const csrfHeaders = await loginApi(request)

    const modelId = await scriptedModelId(request)

    const agentRes = await request.post(`${API_BASE}/api/agents`, {
      headers: csrfHeaders,
      data: {
        name: '업무 정리 도우미',
        system_prompt: 'You are a test agent for E2E smoke tests.',
        model_id: modelId,
      },
    })
    expect(agentRes.ok()).toBeTruthy()
    agentId = await getEntityId(await agentRes.json(), 'agent')

    const convRes = await request.post(`${API_BASE}/api/agents/${agentId}/conversations`, {
      headers: { ...csrfHeaders, Connection: 'close' },
      data: {},
    })
    expect(convRes.ok()).toBeTruthy()
    conversationId = await getEntityId(await convRes.json(), 'conversation')
  })

  test.afterAll(async ({ request }) => {
    await removeSmokeAgent(request, agentId)
  })

  test('/agents/[id]/conversations/[cid] - chat page loads', async ({ page, errors }) => {
    await page.goto(`/agents/${agentId}/conversations/${conversationId}`)
    await page.waitForLoadState('domcontentloaded')

    const main = page.getByRole('main')

    await expect(main.getByRole('heading', { name: '업무 정리 도우미' }).first()).toBeVisible()
    await main.getByRole('button', { name: '더보기 메뉴' }).click()
    await expect(page.getByRole('menuitem', { name: '새 대화' })).toBeVisible()
    await expect(page.getByRole('menuitem', { name: '설정' })).toBeVisible()
    await page.keyboard.press('Escape')
    await expect(main.getByText('대화를 시작해보세요.')).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('/agents/[id]/settings - settings page loads', async ({ page, errors }) => {
    await page.goto(`/agents/${agentId}/settings`)
    await page.waitForLoadState('domcontentloaded')

    const main = page.getByRole('main')

    await expect(page.locator('header input').first()).toHaveValue('업무 정리 도우미')
    await expect(main.getByPlaceholder('에이전트 지침을 입력하세요')).toHaveValue(
      'You are a test agent for E2E smoke tests.',
    )
    await expect(main.getByRole('button', { name: '저장', exact: true })).toBeVisible()
    await expect(main.getByRole('button', { name: '저장 전 지침 비교', exact: true })).toBeVisible()
    await expect(main.getByRole('button', { name: '에이전트 더 보기' })).toBeVisible()
    await expect(main.getByRole('button', { name: '에이전트 삭제' })).toHaveCount(0)

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('/agents/[id] - redirects to conversation', async ({ page, errors }) => {
    await page.goto(`/agents/${agentId}`)
    await page.waitForURL(`**/agents/${agentId}/conversations/**`, { timeout: 10_000 })
    await page.waitForLoadState('domcontentloaded')

    await expect(
      page.getByRole('main').getByRole('heading', { name: '업무 정리 도우미' }).first(),
    ).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })
})

test.describe('Smoke Test - Chat Navigator', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  let agentId: string
  let conversationId: string

  test.beforeAll(async ({ request }) => {
    const csrfHeaders = await loginApi(request)

    const modelId = await scriptedModelId(request)
    const agentRes = await request.post(`${API_BASE}/api/agents`, {
      headers: csrfHeaders,
      data: {
        name: '고객 문의 도우미',
        system_prompt: 'Test agent for chat navigator smoke tests.',
        model_id: modelId,
      },
    })
    expect(agentRes.ok()).toBeTruthy()
    agentId = await getEntityId(await agentRes.json(), 'agent')

    const convRes = await request.post(`${API_BASE}/api/agents/${agentId}/conversations`, {
      headers: { ...csrfHeaders, Connection: 'close' },
      data: { title: 'Navigator smoke session' },
    })
    expect(convRes.ok()).toBeTruthy()
    conversationId = await getEntityId(await convRes.json(), 'conversation')
  })

  test.afterAll(async ({ request }) => {
    await removeSmokeAgent(request, agentId)
  })

  test('sidebar renders the agent group with a session row and row menu', async ({
    page,
    errors,
  }) => {
    await page.goto(`/agents/${agentId}/conversations/${conversationId}`)
    await page.waitForLoadState('domcontentloaded')

    await expect(page.getByText('고객 문의 도우미').first()).toBeVisible()
    const sessionRow = page.locator(
      `[data-chat-session-href="/agents/${agentId}/conversations/${conversationId}"]`,
    )
    await expect(sessionRow).toBeVisible()
    await expect(sessionRow.getByText('Navigator smoke session')).toBeVisible()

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
    await expect(page.getByText('고객 문의 도우미').first()).toBeVisible()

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
    await expect(page.getByText('고객 문의 도우미').first()).toBeVisible()

    await page.getByRole('button', { name: '에이전트 검색' }).click()
    await page
      .getByRole('textbox', { name: '에이전트 또는 대화 검색' })
      .fill('Navigator smoke session')
    await expect(page.getByText('검색 결과', { exact: true })).toBeVisible({ timeout: 15_000 })
    const href = `/agents/${agentId}/conversations/${conversationId}`
    const result = page.locator(`[data-chat-session-href="${href}"]`)
    await expect(result.getByText('Navigator smoke session', { exact: true })).toBeVisible()
    await expect(result.getByRole('link')).toHaveAttribute('href', href)
    await expect(page.getByText('검색 결과가 없습니다')).toHaveCount(0)

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })
})

test.describe('Smoke Test - Dialogs', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  let agentId: string

  test.beforeAll(async ({ request }) => {
    const csrfHeaders = await loginApi(request)

    const modelId = await scriptedModelId(request)
    const agentRes = await request.post(`${API_BASE}/api/agents`, {
      headers: { ...csrfHeaders, Connection: 'close' },
      data: {
        name: '일정 관리 도우미',
        system_prompt: 'Test agent for dialog smoke tests.',
        model_id: modelId,
      },
    })
    expect(agentRes.ok()).toBeTruthy()
    agentId = await getEntityId(await agentRes.json(), 'agent')
  })

  test.afterAll(async ({ request }) => {
    await removeSmokeAgent(request, agentId)
  })

  test('models page - "모델 추가" dialog opens', async ({ page, errors }) => {
    await page.goto('/models')
    await page.waitForLoadState('domcontentloaded')
    await expect(page.getByTestId('show-hidden')).toBeVisible()

    await page.getByRole('button', { name: '새 모델' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog.getByRole('heading', { name: '모델 추가' })).toBeVisible()
    await expect(
      dialog.getByText(
        '자격증명으로 모델을 탐색하거나, 프리뷰/비공개 배포용 사용자 지정 ID를 직접 입력하세요.',
      ),
    ).toBeVisible()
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
    await page.keyboard.press('Escape')

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('tools page - prebuilt auth dialog opens', async ({ page, errors }) => {
    await page.goto('/tools')
    await page.waitForLoadState('domcontentloaded')

    const authButtons = page.getByRole('button', { name: /키 설정|개별 키 설정|키 변경/ })

    if ((await authButtons.count()) > 0) {
      const authButton = authButtons.first()
      await expect(authButton).toBeVisible()
      await authButton.click()

      await page.waitForSelector('[role="dialog"]', { timeout: 5_000 })

      const authDialogContent = page.getByText('이 도구를 사용하려면 API 키를 설정하세요.')
      if (await authDialogContent.isVisible({ timeout: 2_000 }).catch(() => false)) {
        await expect(authDialogContent).toBeVisible()
      } else {
        await page.keyboard.press('Escape')
        await expect(page.getByRole('dialog').first()).toBeHidden({ timeout: 5_000 })

        await authButton.click()
        await page.waitForSelector('[role="dialog"]', { timeout: 5_000 })

        const dialogVisible = await page
          .getByText('이 도구를 사용하려면 API 키를 설정하세요.')
          .isVisible({ timeout: 2_000 })
          .catch(() => false)

        if (dialogVisible) {
          await expect(page.getByText('이 도구를 사용하려면 API 키를 설정하세요.')).toBeVisible()
        }
      }

      await page.keyboard.press('Escape')
    } else {
      await expect(page.getByRole('heading', { name: '도구' })).toBeVisible()
    }

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('settings page - Fix right rail renders', async ({ page, errors }) => {
    const apiOrigin = new URL(API_BASE).origin
    const history = new Map<string, number>()
    page.on('response', (response) => {
      const url = new URL(response.url())
      if (
        url.origin !== apiOrigin ||
        response.request().method() !== 'GET' ||
        url.searchParams.has('before') ||
        url.searchParams.has('runId')
      )
        return
      const match = /^\/api\/conversations\/([^/]+)\/ag-ui\/(?:history-page|snapshot)$/.exec(
        url.pathname,
      )
      if (match && response.status() !== 409 && !history.has(match[1])) {
        history.set(match[1], response.status())
      }
    })
    const [binding] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.request().method() === 'PUT' &&
          response.url() === `${API_BASE}/api/agents/${agentId}/assistant/conversation/settings`,
        { timeout: 30_000 },
      ),
      page.goto(`/agents/${agentId}/settings`),
    ])
    expect(binding.status(), '설정 편집용 대화를 열 수 없습니다.').toBe(200)
    const data: unknown = await binding.json()
    if (!isRecord(data) || typeof data.conversation_id !== 'string' || !data.conversation_id) {
      throw new Error('설정 편집용 대화의 ID가 없습니다.')
    }
    const conversationId = data.conversation_id
    const historyError = '설정 편집용 대화의 이력을 불러오지 못했습니다.'
    await expect
      .poll(() => history.get(conversationId), {
        message: historyError,
        timeout: 30_000,
      })
      .toBeDefined()
    expect(history.get(conversationId), historyError).toBe(200)

    const tab = page.getByRole('tab', { name: '대화로 수정하기', exact: true })
    await expect(tab).toBeVisible()
    await expect(tab).toHaveAttribute('aria-selected', 'true')
    const panel = page.getByRole('tabpanel', { name: '대화로 수정하기', exact: true })
    await expect(
      panel.getByRole('heading', { level: 3, name: '일정 관리 도우미 수정', exact: true }),
    ).toBeVisible({ timeout: 30_000 })
    await expect(panel.getByText('예시를 누르면 채팅창에 입력돼요.', { exact: true })).toBeVisible()
    const example = 'tavily 검색 도구 추가해줘'
    await panel.getByRole('button', { name: `"${example}"`, exact: true }).click()
    await expect(panel.locator('textarea[data-moldy-composer-input="true"]')).toHaveValue(example)

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('settings page - "에이전트 삭제" confirmation dialog opens', async ({ page, errors }) => {
    await page.goto(`/agents/${agentId}/settings`)
    await page.waitForLoadState('domcontentloaded')

    await page.getByRole('button', { name: '에이전트 더 보기' }).click()
    await page.getByRole('menuitem', { name: '에이전트 삭제' }).click()
    const dialog = page.getByRole('alertdialog')
    await expect(dialog.getByText('에이전트를 삭제하시겠습니까?')).toBeVisible()
    await expect(
      dialog.getByText('이 작업은 되돌릴 수 없습니다. 에이전트와 관련된 모든 대화가 삭제됩니다.'),
    ).toBeVisible()
    await expect(dialog.getByRole('button', { name: '취소' })).toBeVisible()
    await expect(dialog.getByRole('button', { name: '삭제' })).toBeVisible()
    await dialog.getByRole('button', { name: '취소' }).click()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })
})

test.describe('Smoke Test - Conversational Creation', () => {
  test('/agents/new/conversational - page loads with mocked session', async ({ page, errors }) => {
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

    await expect(page.getByRole('heading', { name: '새 에이전트 만들기', level: 1 })).toBeVisible()
    await expect(page.getByRole('heading', { name: '자연어로 에이전트 만들기' })).toBeVisible()
    await expect(page.getByPlaceholder('메시지 입력...')).toBeVisible()
    await expect(page.getByRole('button', { name: '전송' })).toBeVisible()

    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })
})
