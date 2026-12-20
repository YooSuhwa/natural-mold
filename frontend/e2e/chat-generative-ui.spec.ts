import { API_BASE, apiDeleteOk, expect, test } from './fixtures'
import { sendMessage, setupLangGraphV3Agent } from './langgraph-v3-helpers'

test.describe('Chat generative UI (ui_data demo)', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')


  test('renders a demo_note data part in the bubble and keeps it after reload', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(180_000)
    const setup = await setupLangGraphV3Agent(request)

    const DEMO_TEXT = 'E2E generative UI demo note.'
    const FINAL_TEXT = 'E2E generative UI demo rendered.'
    const demoNote = page.locator('[data-testid="data-ui-demo-note"]')
    const userBubbles = page.locator('[data-moldy-message-role="user"]')

    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`, {
        waitUntil: 'domcontentloaded',
      })
      await sendMessage(page, 'E2E_UI_DATA_DEMO 제너레이티브 UI 데모 렌더 확인')

      await expect(page.getByText(FINAL_TEXT).last()).toBeVisible({ timeout: 60_000 })

      await expect(demoNote).toHaveCount(1, { timeout: 15_000 })
      await expect(demoNote).toContainText(DEMO_TEXT)
      await expect(userBubbles).toHaveCount(1)

      await page.reload({ waitUntil: 'domcontentloaded' })
      await expect(page.getByText(FINAL_TEXT).last()).toBeVisible({ timeout: 60_000 })
      await expect(demoNote).toHaveCount(1, { timeout: 15_000 })
      await expect(demoNote).toContainText(DEMO_TEXT)

      expect(errors.console, 'console errors during generative UI demo').toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('renders a data_table data part with headers and rows (Phase 2)', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(180_000)
    const setup = await setupLangGraphV3Agent(request)

    const FINAL_TEXT = 'E2E generative UI demo rendered.'
    const table = page.locator('[data-testid="data-ui-data-table"]')

    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`, {
        waitUntil: 'domcontentloaded',
      })
      await sendMessage(page, 'E2E_UI_DATA_TABLE 데이터 테이블 렌더 확인')

      await expect(page.getByText(FINAL_TEXT).last()).toBeVisible({ timeout: 60_000 })
      await expect(table).toHaveCount(1, { timeout: 15_000 })
      await expect(table.getByText('이름')).toBeVisible()
      await expect(table.getByText('Alice')).toBeVisible()
      await expect(table.getByText('95')).toBeVisible()

      await page.reload({ waitUntil: 'domcontentloaded' })
      await expect(page.getByText(FINAL_TEXT).last()).toBeVisible({ timeout: 60_000 })
      await expect(table).toHaveCount(1, { timeout: 15_000 })
      await expect(table.getByText('Alice')).toBeVisible()

      expect(errors.console, 'console errors during data_table render').toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('renders a chart data part as an SVG bar chart (Phase 2)', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(180_000)
    const setup = await setupLangGraphV3Agent(request)

    const FINAL_TEXT = 'E2E generative UI demo rendered.'
    const chart = page.locator('[data-testid="data-ui-chart"]')

    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`, {
        waitUntil: 'domcontentloaded',
      })
      await sendMessage(page, 'E2E_UI_DATA_CHART 차트 렌더 확인')

      await expect(page.getByText(FINAL_TEXT).last()).toBeVisible({ timeout: 60_000 })
      const expectWeeklyChart = async () => {
        await expect(chart).toHaveCount(1, { timeout: 15_000 })
        await expect(chart).toHaveAttribute('data-chart-type', 'bar')
        const graphic = chart.getByRole('img')
        await expect(graphic).toBeVisible()
        await expect(graphic).toHaveAccessibleDescription('Mon 12, Tue 19, Wed 7, Thu 22, Fri 15')
        await expect(graphic.locator('rect')).toHaveCount(5)
        for (const label of ['Mon', '12', 'Tue', '19', 'Wed', '7', 'Thu', '22', 'Fri', '15']) {
          await expect(graphic.getByText(label, { exact: true })).toBeVisible()
        }
      }
      await expectWeeklyChart()

      await page.reload({ waitUntil: 'domcontentloaded' })
      await expect(page.getByText(FINAL_TEXT).last()).toBeVisible({ timeout: 60_000 })
      await expectWeeklyChart()

      expect(errors.console, 'console errors during chart render').toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('renders a stats data part as a KPI grid (Phase 2)', async ({ page, request, errors }) => {
    test.setTimeout(180_000)
    const setup = await setupLangGraphV3Agent(request)

    const FINAL_TEXT = 'E2E generative UI demo rendered.'
    const stats = page.locator('[data-testid="data-ui-stats"]')

    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`, {
        waitUntil: 'domcontentloaded',
      })
      await sendMessage(page, 'E2E_UI_DATA_STATS 통계 렌더 확인')

      await expect(page.getByText(FINAL_TEXT).last()).toBeVisible({ timeout: 60_000 })
      await expect(stats).toHaveCount(1, { timeout: 15_000 })
      await expect(stats.getByText('총 요청')).toBeVisible()
      await expect(stats.getByText('1,240')).toBeVisible()

      await page.reload({ waitUntil: 'domcontentloaded' })
      await expect(page.getByText(FINAL_TEXT).last()).toBeVisible({ timeout: 60_000 })
      await expect(stats).toHaveCount(1, { timeout: 15_000 })

      expect(errors.console, 'console errors during stats render').toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('renders a terminal data part as a mono output block (Phase 2)', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(180_000)
    const setup = await setupLangGraphV3Agent(request)

    const FINAL_TEXT = 'E2E generative UI demo rendered.'
    const terminal = page.locator('[data-testid="data-ui-terminal"]')

    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`, {
        waitUntil: 'domcontentloaded',
      })
      await sendMessage(page, 'E2E_UI_DATA_TERMINAL 터미널 렌더 확인')

      await expect(page.getByText(FINAL_TEXT).last()).toBeVisible({ timeout: 60_000 })
      await expect(terminal).toHaveCount(1, { timeout: 15_000 })
      await expect(terminal.getByText('$ pytest -q')).toBeVisible()
      await expect(terminal.getByText('exit 0')).toBeVisible()

      await page.reload({ waitUntil: 'domcontentloaded' })
      await expect(page.getByText(FINAL_TEXT).last()).toBeVisible({ timeout: 60_000 })
      await expect(terminal).toHaveCount(1, { timeout: 15_000 })

      expect(errors.console, 'console errors during terminal render').toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })

  test('multi-turn: each turn\'s ui_data stays in its own bubble (no collapse, after reload)', async ({
    page,
    request,
    errors,
  }) => {
    test.setTimeout(240_000)
    const setup = await setupLangGraphV3Agent(request)

    const FINAL_TEXT = 'E2E generative UI demo rendered.'
    const table = page.locator('[data-testid="data-ui-data-table"]')
    const chart = page.locator('[data-testid="data-ui-chart"]')
    const tableBubble = page.locator('[data-moldy-message-id]').filter({ has: table })

    try {
      await page.goto(`/agents/${setup.parentAgentId}/conversations/${setup.conversationId}`, {
        waitUntil: 'domcontentloaded',
      })

      await sendMessage(page, 'E2E_UI_DATA_TABLE 첫 번째 턴')
      await expect(table).toHaveCount(1, { timeout: 60_000 })
      await expect(page.getByText(FINAL_TEXT)).toHaveCount(1, { timeout: 30_000 })

      const second = 'E2E_UI_DATA_CHART 두 번째 턴'
      const form = page.locator('form[data-moldy-thread-composer]:visible')
      await form.locator('textarea[data-moldy-composer-input="true"]').fill(second)
      await form.locator('button[type="submit"]').click()
      await expect(
        page.locator('[data-moldy-message-role="user"]').getByText(second, { exact: true }),
      ).toHaveCount(1)
      await expect(chart).toHaveCount(1, { timeout: 60_000 })

      await expect(table).toHaveCount(1)
      await expect(chart).toHaveCount(1)
      await expect(tableBubble.locator('[data-testid="data-ui-chart"]')).toHaveCount(0)

      await page.reload({ waitUntil: 'domcontentloaded' })
      await expect(table).toHaveCount(1, { timeout: 60_000 })
      await expect(chart).toHaveCount(1, { timeout: 15_000 })
      await expect(
        page.locator('[data-moldy-message-id]').filter({ has: table }).locator('[data-testid="data-ui-chart"]'),
      ).toHaveCount(0)

      expect(errors.console, 'console errors during multi-turn ui_data').toEqual([])
    } finally {
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.parentAgentId}`, setup.csrfHeaders)
      await apiDeleteOk(request, `${API_BASE}/api/agents/${setup.childAgentId}`, setup.csrfHeaders)
    }
  })
})
