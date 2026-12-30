import { installInspectedSkill } from './helpers/skill-intake'
import JSZip from 'jszip'
import sharp from 'sharp'
import { isSeededScriptedModel } from './helpers/scripted-model'
import editorPin from '../src/lib/api/text-engine.json'
import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs/promises'
import path from 'node:path'
import {
  request as playwrightRequest,
  type APIRequestContext,
  type Locator,
  type Page,
  type Response,
} from '@playwright/test'
import { test, expect } from './fixtures'
import { waitForAgUiStart } from './helpers/ag-ui-run-receipt'
import { approveExecuteInSkill, waitForAcceptedRunStart } from './langgraph-v3-helpers'

const BACKEND_PORT = process.env.E2E_BACKEND_PORT ?? '8001'
const API_BASE = process.env.E2E_API_BASE_URL ?? `http://localhost:${BACKEND_PORT}`
const E2E_EMAIL = process.env.E2E_USER_EMAIL ?? process.env.E2E_EMAIL ?? 'playwright-e2e@moldy.dev'
const E2E_PASSWORD =
  process.env.E2E_USER_PASSWORD ?? process.env.E2E_PASSWORD ?? 'correct horse battery staple 42'
const AGENT_NAME = '업무 문서 작성 도우미'
const UI_TIMEOUT_MS = 20_000
const ARTIFACT_TIMEOUT_MS = 75_000
const SLOW_ARTIFACT_TIMEOUT_MS = 120_000

const SKILL_SLUGS = [
  'markdown-document',
  'docx-document',
  'xlsx-spreadsheet',
  'pptx-presentation',
  'patent-hwpx-generator',
] as const

interface MarketplaceItem {
  id: string
  slug: string
  installation: {
    installed_resource_id?: string | null
  }
}

interface ModelRow {
  id: string
  provider: string
  model_name: string
}

interface AgentRow {
  id: string
}

interface ConversationRow {
  id: string
}

interface ArtifactRow {
  id: string
  display_name: string
  extension?: string | null
  status: string
}

interface RunRow {
  id: string
  parent_run_id: string | null
  status: string
}

interface E2ESetup {
  agentId: string
  conversationId: string
  csrfHeaders: Record<string, string>
}

interface ViewerCase {
  marker: string
  skill: (typeof SKILL_SLUGS)[number]
  filename: string
  extension: string
  verify: (page: Page) => Promise<void>
}

async function failWithBody(
  label: string,
  response: { status: () => number; text: () => Promise<string> },
) {
  const body = await response.text().catch(() => '')
  throw new Error(`${label} failed (${response.status()}): ${body.slice(0, 800)}`)
}

async function loginApi(request: APIRequestContext): Promise<Record<string, string>> {
  const res = await request.post(`${API_BASE}/api/auth/login`, {
    data: { email: E2E_EMAIL, password: E2E_PASSWORD },
  })
  if (!res.ok()) {
    await failWithBody('E2E API login', res)
  }
  const body = (await res.json()) as { csrf_token: string }
  return { 'X-CSRF-Token': body.csrf_token }
}

async function getJson<T>(request: APIRequestContext, url: string): Promise<T> {
  const res = await request.get(url)
  if (!res.ok()) {
    await failWithBody(`GET ${url}`, res)
  }
  return (await res.json()) as T
}

async function postJson<T>(
  request: APIRequestContext,
  url: string,
  csrfHeaders: Record<string, string>,
  data: Record<string, unknown>,
): Promise<T> {
  const res = await request.post(url, { headers: csrfHeaders, data })
  if (!res.ok()) {
    await failWithBody(`POST ${url}`, res)
  }
  return (await res.json()) as T
}

async function deleteOk(
  request: APIRequestContext,
  url: string,
  csrfHeaders: Record<string, string>,
): Promise<void> {
  const res = await request.delete(url, { headers: csrfHeaders })
  if (!res.ok() && res.status() !== 404) {
    await failWithBody(`DELETE ${url}`, res)
  }
}

function yyyymmddSeoul(): string {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone: 'Asia/Seoul',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  })
    .format(new Date())
    .replaceAll('-', '')
}

async function setupDocumentAgent(request: APIRequestContext): Promise<E2ESetup> {
  const csrfHeaders = await loginApi(request)
  const items = await getJson<MarketplaceItem[]>(
    request,
    `${API_BASE}/api/marketplace/items?resource_type=skill&source_kind=system_seed&limit=200`,
  )
  const itemBySlug = new Map(items.map((item) => [item.slug, item]))
  const missing = SKILL_SLUGS.filter((slug) => !itemBySlug.has(slug))
  expect(missing, 'document marketplace skills should be seeded').toEqual([])

  const installedSkillIds: string[] = []
  const skills = test.info().config.metadata.requireEngines
    ? [...SKILL_SLUGS, 'verified-document']
    : SKILL_SLUGS
  for (const slug of skills) {
    const item = itemBySlug.get(slug)
    if (!item) throw new Error(`Missing marketplace item: ${slug}`)
    const installation = await installInspectedSkill(request, csrfHeaders, item.id)
    const installedSkillId = installation.installed_skill_id
    if (!installedSkillId) throw new Error(`Marketplace install did not return a skill id: ${slug}`)
    installedSkillIds.push(installedSkillId)
  }

  const models = await getJson<ModelRow[]>(request, `${API_BASE}/api/models`)
  const scriptedModel = models.find(isSeededScriptedModel)
  expect(scriptedModel, 'E2E scripted document model should be seeded').toBeTruthy()

  const agent = await postJson<AgentRow>(request, `${API_BASE}/api/agents`, csrfHeaders, {
    name: AGENT_NAME,
    description: 'Generates deterministic document artifacts for E2E viewer verification.',
    system_prompt:
      'You are an E2E document artifact test agent. Use execute_in_skill exactly when the scripted model requests it.',
    model_id: scriptedModel?.id,
    tool_ids: [],
    mcp_tool_ids: [],
    skill_ids: installedSkillIds,
    sub_agent_ids: [],
    middleware_configs: [],
  })

  const conversation = await postJson<ConversationRow>(
    request,
    `${API_BASE}/api/agents/${agent.id}/conversations`,
    csrfHeaders,
    { title: 'Document Artifact Viewer E2E' },
  )

  return { agentId: agent.id, conversationId: conversation.id, csrfHeaders }
}

async function sendMessage(page: Page, text: string): Promise<void> {
  const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
  await expect(composer).toBeVisible({ timeout: UI_TIMEOUT_MS })
  await expect(composer).toBeEnabled({ timeout: UI_TIMEOUT_MS })
  await composer.fill(text)
  await expect(page.getByRole('button', { name: /^(전송|Send)$/, exact: true })).toBeEnabled({
    timeout: UI_TIMEOUT_MS,
  })
  await composer.press('Enter')
}

async function waitForArtifactByName(
  request: APIRequestContext,
  conversationId: string,
  filename: string,
  timeout = ARTIFACT_TIMEOUT_MS,
): Promise<ArtifactRow> {
  let latest: ArtifactRow[] = []
  await expect
    .poll(
      async () => {
        latest = await getJson<ArtifactRow[]>(
          request,
          `${API_BASE}/api/conversations/${conversationId}/artifacts`,
        )
        return latest.some((artifact) => artifact.display_name === filename)
      },
      { timeout, intervals: [500, 1000, 2000, 5000] },
    )
    .toBe(true)
  const artifact = latest.find((item) => item.display_name === filename)
  if (!artifact) throw new Error(`Artifact not found after polling: ${filename}`)
  return artifact
}

async function waitForActiveRun(
  request: APIRequestContext,
  conversationId: string,
): Promise<RunRow> {
  let latest: RunRow | null = null
  await expect
    .poll(
      async () => {
        latest = await getJson<RunRow | null>(
          request,
          `${API_BASE}/api/conversations/${conversationId}/runs/active`,
        )
        return latest?.status ?? null
      },
      { timeout: 20_000, intervals: [300, 500, 1000] },
    )
    .toMatch(/queued|running|canceling/)
  if (!latest) throw new Error('No active run found')
  return latest
}

async function waitForRunStatus(
  request: APIRequestContext,
  conversationId: string,
  runId: string,
  status: string,
  timeout = 20_000,
): Promise<RunRow> {
  let latest: RunRow | null = null
  await expect
    .poll(
      async () => {
        latest = await getJson<RunRow>(
          request,
          `${API_BASE}/api/conversations/${conversationId}/runs/${runId}`,
        )
        return latest.status
      },
      { timeout, intervals: [300, 500, 1000] },
    )
    .toBe(status)
  if (!latest) throw new Error(`Run ${runId} polling never returned a row`)
  return latest
}

async function openArtifactViewer(page: Page, filename: string): Promise<void> {
  await page.getByRole('button', { name: /파일 패널|Artifacts/ }).click()
  const artifactButton = page
    .locator('[data-slot="chat-right-rail"]')
    .getByRole('button')
    .filter({ has: page.getByText(filename, { exact: true }) })
    .last()
  await expect(artifactButton).toBeVisible({ timeout: 20_000 })
  await artifactButton.click()
  await expect(
    artifactViewerPanel(page, filename).getByRole('heading', { name: filename, exact: true }),
  ).toBeVisible()
}

async function checkPreviewZoom(view: Locator) {
  const body = view.locator('[data-slot="document-body"]')
  await expect(body).toBeVisible()
  const relativeWidth = () =>
    body.evaluate((el) => {
      const viewport = el.parentElement
      if (!el.isConnected || !viewport?.clientWidth) return 0
      return el.getBoundingClientRect().width / viewport.clientWidth
    })
  await expect.poll(relativeWidth).toBeCloseTo(1, 2)
  const zoomIn = view.getByRole('button', { name: '확대', exact: true })
  await expect(view.getByText('100%', { exact: true })).toBeVisible()
  await zoomIn.focus()
  await zoomIn.press('Enter')
  await expect(view.getByText('125%', { exact: true })).toBeVisible()
  await expect(view.locator('[data-slot="document-body"]')).toHaveCSS('zoom', '1.25')
  await expect.poll(relativeWidth).toBeCloseTo(1.25, 2)
  await view.getByRole('button', { name: '축소', exact: true }).click()
  await expect(view.getByText('100%', { exact: true })).toBeVisible()
  await expect.poll(relativeWidth).toBeCloseTo(1, 2)
}

async function openDocumentTools(panel: Locator) {
  const toggle = panel.locator('details > summary').filter({ hasText: '문서 도구' })
  await expect(toggle).toBeVisible()
  if (!(await toggle.evaluate((node) => node.parentElement?.hasAttribute('open'))))
    await toggle.click()
}

function artifactViewerPanel(page: Page, filename: string): Locator {
  return page
    .getByRole('complementary')
    .and(page.locator('[data-slot="chat-right-rail"]'))
    .filter({ has: page.getByRole('heading', { name: filename, exact: true }) })
    .first()
}

function wordText(panel: Locator, text: string) {
  if (test.info().config.metadata.word) {
    return panel.getByTestId('word-body').contentFrame().getByText(text).first()
  }
  return panel.getByText(text).first()
}

async function checkChart(panel: Page, values: string[]) {
  const frame = panel.getByTestId('sheet-chart')
  await expect(frame).toBeVisible({ timeout: 30000 })
  const body = frame.contentFrame()
  await expect(body.getByText('출고 현황')).toBeVisible()
  await expect(body.locator('svg rect')).toHaveCount(values.length)
  await expect(body.locator('.data-label')).toHaveText(values)
  await expect(body.locator('button,input,a[href]')).toHaveCount(0)
}

async function printedChart(frame: Locator, captureDir: string) {
  const { data, info } = await sharp(
    await frame.screenshot({ path: path.join(captureDir, 'pdf-surface.png') }),
  )
    .removeAlpha()
    .raw()
    .toBuffer({ resolveWithObject: true })
  const columns: number[] = []
  for (let x = 0; x < info.width; x++) {
    let run = 0
    let longest = 0
    for (let y = 0; y < info.height; y++) {
      const pos = (y * info.width + x) * info.channels
      const orange =
        data[pos] > 204 && data[pos + 1] > 75 && data[pos + 1] < 165 && data[pos + 2] < 95
      run = orange ? run + 1 : 0
      longest = Math.max(longest, run)
    }
    columns.push(longest)
  }
  const bars: number[] = []
  for (let i = 0; i < columns.length; i++) {
    if (columns[i] < 25) continue
    if (i === 0 || columns[i - 1] < 25) bars.push(columns[i])
    else bars[bars.length - 1] = Math.max(bars[bars.length - 1], columns[i])
  }
  return (
    bars.length === 3 &&
    bars[0] > info.width * 0.1 &&
    Math.abs(bars[0] - bars[2]) <= 2 &&
    Math.abs(bars[1] / bars[0] - 0.9) < 0.035
  )
}

async function visibleCanvasPixelCount(canvas: Locator): Promise<number> {
  return canvas.evaluate((element) => {
    const canvasElement = element as HTMLCanvasElement
    const context = canvasElement.getContext('2d')
    if (!context) return 0
    const width = canvasElement.width
    const height = canvasElement.height
    if (!width || !height) return 0
    const data = context.getImageData(0, 0, width, height).data
    let count = 0
    for (let index = 0; index < data.length; index += 4) {
      const alpha = data[index + 3] ?? 0
      const red = data[index] ?? 255
      const green = data[index + 1] ?? 255
      const blue = data[index + 2] ?? 255
      if (alpha > 0 && (red < 245 || green < 245 || blue < 245)) count += 1
    }
    return count
  })
}

async function screenshot(page: Page, captureDir: string, filename: string): Promise<void> {
  await page.screenshot({
    path: path.join(captureDir, filename),
    fullPage: true,
    animations: 'disabled',
  })
}

async function locatorWidth(locator: Locator): Promise<number> {
  const box = await locator.boundingBox()
  if (!box) throw new Error('Expected locator to have a bounding box')
  return box.width
}

async function dragHorizontally(page: Page, locator: Locator, deltaX: number): Promise<void> {
  const box = await locator.boundingBox()
  if (!box) throw new Error('Expected drag handle to have a bounding box')
  const startX = box.x + box.width / 2
  const startY = box.y + Math.min(40, box.height / 2)
  await page.mouse.move(startX, startY)
  await page.mouse.down()
  await page.mouse.move(startX + deltaX, startY)
  await page.mouse.up()
}

async function verifyRightRailResize(page: Page, filename: string): Promise<void> {
  const rail = page.locator('[data-slot="chat-right-rail"]').first()
  const chatPanel = page.locator('section.moldy-panel').first()
  const handle = page.getByRole('separator', {
    name: /파일 패널 크기 조절|Resize files panel/,
  })

  await expect(artifactViewerPanel(page, filename)).toBeVisible()
  const initialRailWidth = await locatorWidth(rail)
  const initialChatWidth = await locatorWidth(chatPanel)

  await dragHorizontally(page, handle, -160)
  await expect.poll(() => locatorWidth(rail)).toBeGreaterThan(initialRailWidth + 100)
  await expect.poll(() => locatorWidth(chatPanel)).toBeLessThan(initialChatWidth - 100)
  const stableExpandedWidth = await locatorWidth(rail)

  await dragHorizontally(page, handle, 420)
  await expect.poll(() => locatorWidth(rail)).toBeLessThan(20)

  await page.getByRole('button', { name: /파일 패널|Artifacts/ }).click()
  await expect.poll(() => locatorWidth(rail)).toBeGreaterThan(stableExpandedWidth - 8)
}

test.describe('Document artifact viewers', () => {
  test.skip(process.env.PW_SKIP_BACKEND === '1', 'Requires the FastAPI backend')

  let setup: E2ESetup
  let captureDir: string
  let api: APIRequestContext

  test.beforeAll(async () => {
    api = await playwrightRequest.newContext({
      baseURL: API_BASE,
      storageState: { cookies: [], origins: [] },
    })
    setup = await setupDocumentAgent(api)
    captureDir = path.resolve(
      process.cwd(),
      '..',
      'output',
      'e2e-captures',
      `${yyyymmddSeoul()}-document-artifacts`,
    )
    await fs.mkdir(captureDir, { recursive: true })
  })

  test.afterAll(async () => {
    if (setup?.agentId) {
      await deleteOk(api, `${API_BASE}/api/agents/${setup.agentId}`, setup.csrfHeaders)
    }
    await api?.dispose()
  })

  test('generates and previews DOCX, XLSX, PPTX, and HWPX artifacts', async ({ page, errors }) => {
    test.setTimeout(test.info().config.metadata.requireEngines ? 240_000 : 180_000)
    const cases: ViewerCase[] = [
      {
        marker: 'E2E_MARKDOWN_FILE',
        skill: 'markdown-document',
        filename: 'notice.md',
        extension: 'md',
        verify: async (viewerPage) => {
          const viewer = artifactViewerPanel(viewerPage, 'notice.md')
          await expect(viewer.getByText('봄 행사 안내')).toBeVisible()
          await expect(viewer.getByText('담당자 이서준')).toBeVisible()
          await expect(viewer.getByText('행사일 2027-03-04')).toBeVisible()
        },
      },
      {
        marker: 'E2E_DOCX',
        skill: 'docx-document',
        filename: 'moldy-docx-demo.docx',
        extension: 'docx',
        verify: async (viewerPage) => {
          await expect(
            wordText(
              artifactViewerPanel(viewerPage, 'moldy-docx-demo.docx'),
              'Moldy 문서 생성 검증 보고서',
            ),
          ).toBeVisible({ timeout: 30_000 })
        },
      },
      {
        marker: 'E2E_XLSX',
        skill: 'xlsx-spreadsheet',
        filename: 'moldy-xlsx-demo.xlsx',
        extension: 'xlsx',
        verify: async (viewerPage) => {
          const panel = artifactViewerPanel(viewerPage, 'moldy-xlsx-demo.xlsx')
          await expect(panel.getByText('검증요약').first()).toBeVisible({
            timeout: 30_000,
          })
          await expect(panel.getByText('JS runner').first()).toBeVisible()
        },
      },
      {
        marker: 'E2E_PPTX',
        skill: 'pptx-presentation',
        filename: 'moldy-pptx-demo.pptx',
        extension: 'pptx',
        verify: async (viewerPage) => {
          const canvas = artifactViewerPanel(viewerPage, 'moldy-pptx-demo.pptx').getByTestId(
            'pptx-preview-canvas',
          )
          await expect(canvas).toBeVisible({ timeout: 30_000 })
          await expect(canvas).toHaveAttribute(
            'data-renderer',
            test.info().config.metadata.slides ? 'isolated' : 'builtin',
          )
          await expect
            .poll(() => visibleCanvasPixelCount(canvas), {
              timeout: 30_000,
              intervals: [500, 1000, 2000],
            })
            .toBeGreaterThan(100)
        },
      },
      {
        marker: 'E2E_HWPX',
        skill: 'patent-hwpx-generator',
        filename: 'moldy-patent-demo.hwpx',
        extension: 'hwpx',
        verify: async (viewerPage) => {
          const image = artifactViewerPanel(viewerPage, 'moldy-patent-demo.hwpx').getByRole('img', {
            name: 'moldy-patent-demo.hwpx',
          })
          await expect(image).toBeVisible({ timeout: 30_000 })
          await expect
            .poll(
              () =>
                image.evaluate((element) => {
                  const img = element as HTMLImageElement
                  return img.naturalWidth * img.naturalHeight
                }),
              { timeout: 30_000, intervals: [500, 1000, 2000] },
            )
            .toBeGreaterThan(10_000)
        },
      },
    ]

    await page.goto(`/agents/${setup.agentId}/conversations/${setup.conversationId}`)
    await page.waitForLoadState('domcontentloaded')
    await expect(page.getByRole('heading', { name: AGENT_NAME }).first()).toBeVisible()
    await expect(page.getByText('Document Artifact Viewer E2E').first()).toBeVisible()

    for (const item of cases) {
      await test.step(`Generate, approve and verify ${item.filename}`, async () => {
        const { runId: parentRunId, request } = await waitForAgUiStart(
          page,
          () => sendMessage(page, `${item.marker} 문서를 생성해서 artifact viewer로 확인해줘.`),
          setup.conversationId,
        )
        await errors.expectCompletedStream(request)
        const resumedRunId = await approveExecuteInSkill(page, item.skill, errors)
        const resumed = await getJson<RunRow>(
          api,
          `${API_BASE}/api/conversations/${setup.conversationId}/runs/${resumedRunId}`,
        )
        expect(resumed.parent_run_id).toBe(parentRunId)
        await waitForRunStatus(api, setup.conversationId, resumedRunId, 'completed')
        const artifact = await waitForArtifactByName(api, setup.conversationId, item.filename)
        expect(artifact.extension).toBe(item.extension)
        await openArtifactViewer(page, item.filename)
        await item.verify(page)
        if (['docx', 'pptx', 'xlsx', 'hwpx'].includes(item.extension)) {
          await checkPreviewZoom(artifactViewerPanel(page, item.filename))
        }
        await screenshot(page, captureDir, `${item.extension}-viewer.png`)
        if (item !== cases.at(-1) || test.info().config.metadata.requireEngines) {
          const panel = artifactViewerPanel(page, item.filename)
          await panel.getByRole('button', { name: '패널 닫기', exact: true }).click()
          await expect(panel).toBeHidden()
        }
      })
    }

    let lastName = cases[cases.length - 1].filename
    if (test.info().config.metadata.requireEngines) {
      lastName = '검수 내역.hwpx'
      for (const [marker, name] of [
        ['E2E_CHECKED_REPORT', '검수 보고서.docx'],
        ['E2E_CHECKED_SHEET', '검수 집계표.xlsx'],
        ['E2E_CHECKED_SLIDES', '검수 발표 자료.pptx'],
        ['E2E_CHECKED_FORM', '검수 내역.hwpx'],
      ] as const) {
        await waitForAcceptedRunStart(page, setup.conversationId, () =>
          sendMessage(page, marker + ' 예제를 검증한 뒤 새 파일로 만들어 줘.'),
        )
        const resumedId = await approveExecuteInSkill(page, 'verified-document')
        await waitForRunStatus(api, setup.conversationId, resumedId, 'completed')
        const created = await waitForArtifactByName(api, setup.conversationId, name)
        expect(created.extension).toBe(name.split('.').pop())
        await openArtifactViewer(page, name)
        const panel = artifactViewerPanel(page, name)
        if (name.endsWith('.docx'))
          await expect(wordText(panel, '서울 120건')).toBeVisible({ timeout: 30000 })
        else if (name.endsWith('.xlsx'))
          await expect(panel.getByText('241', { exact: true }).first()).toBeVisible({
            timeout: 30000,
          })
        else if (name.endsWith('.pptx')) {
          const canvas = panel.getByTestId('pptx-preview-canvas')
          await expect(canvas).toBeVisible({ timeout: 30000 })
          await expect
            .poll(() => visibleCanvasPixelCount(canvas), { timeout: 30000 })
            .toBeGreaterThan(100)
        } else await expect(panel.getByRole('img', { name })).toBeVisible({ timeout: 30000 })
        if (name !== lastName) {
          await panel.getByRole('button', { name: '패널 닫기', exact: true }).click()
          await expect(panel).toBeHidden()
        }
      }
    }

    await verifyRightRailResize(page, lastName)
    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })

  test('concurrent copy requests produce one working file and keep its source', async ({
    page,
  }) => {
    if (test.info().config.metadata.requireEngines) test.setTimeout(120000)
    const name = 'working-copy.md'
    const bytes = Buffer.from('# 원본 보존 확인\r\n\r\n담당자 이서준\r\n')
    const upload = await api.post(API_BASE + '/api/uploads', {
      headers: setup.csrfHeaders,
      multipart: { file: { name, mimeType: 'text/markdown', buffer: bytes } },
    })
    expect(upload.status(), await upload.text()).toBe(201)
    const source = await upload.json()
    const copy = () =>
      api.post(API_BASE + '/api/documents/working-copies', {
        headers: setup.csrfHeaders,
        data: {
          source_attachment_id: source.id,
          expected_sha256: createHash('sha256').update(bytes).digest('hex'),
          request_id: randomUUID(),
          target_conversation_id: setup.conversationId,
          intent: 'resume',
        },
      })
    const responses = await Promise.all(Array.from({ length: 8 }, copy))
    expect(responses.map((r) => r.status()).sort()).toEqual([
      200, 200, 200, 200, 200, 200, 200, 201,
    ])
    const [left, ...others] = await Promise.all(responses.map((r) => r.json()))
    for (const result of others) expect(result).toEqual(left)
    expect(left.version_number).toBe(1)
    await page.goto(`/agents/${setup.agentId}/conversations/${setup.conversationId}`)
    await expect(page.getByText('Document Artifact Viewer E2E').first()).toBeVisible()
    await openArtifactViewer(page, name)
    await expect(artifactViewerPanel(page, name).getByText('원본 보존 확인')).toBeVisible()
    await checkPreviewZoom(artifactViewerPanel(page, name))
    const edit = page.getByRole('button', { name: '원문 편집', exact: true })
    await expect(edit).toBeVisible()
    const available = await fs
      .access(path.resolve('public', 'document-engines', editorPin.build, 'text.js'))
      .then(
        () => true,
        () => false,
      )
    if (test.info().config.metadata.requireEngines) expect(available).toBeTruthy()
    await edit.click()
    if (available) {
      const modal = page.getByRole('dialog', { name })
      const input = modal.frameLocator('iframe').getByRole('textbox')
      await expect(input).toContainText('담당자 이서준')
      for (const width of [390, 1440]) {
        await page.setViewportSize({ width, height: 850 })
        await expect(input).toBeVisible()
        expect(await modal.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
        await screenshot(page, captureDir, 'edit-' + width + '.png')
      }
      await input.click()
      await input.press('ControlOrMeta+a')
      await page.keyboard.insertText('# 원본 보존 확인\n\n담당자 김하늘 · 12월 21일\n')
      const review = modal.getByRole('button', { name: '변경 검토' })
      await expect(review).toBeEnabled()
      const drafts: string[] = []
      const reviewUrl = '**/api/artifacts/*/file-proposals'
      await page.route(reviewUrl, async (route) => {
        if (route.request().method() !== 'POST') return route.continue()
        const response = await route.fetch()
        expect(response.ok()).toBeTruthy()
        const proposal = await response.json()
        expect(proposal.proposal_id).toBeTruthy()
        drafts.push(proposal.proposal_id)
        if (drafts.length === 1) await route.abort('connectionreset')
        else await route.fulfill({ response })
      })
      await review.click()
      await expect(
        modal.getByText('저장 결과를 확인하지 못했어요. 다시 시도해 주세요.'),
      ).toBeVisible()
      await expect(input).toContainText('김하늘')
      await review.press('Enter')
      await expect(modal.getByText('변경 후')).toBeVisible()
      expect(drafts).toEqual([drafts[0], drafts[0]])
      await page.unroute(reviewUrl)
      await modal.getByRole('button', { name: '취소', exact: true }).click()
      await expect(input).toContainText('김하늘')
      await input.press('ControlOrMeta+s')
      const commitCodes: number[] = []
      const endpoint = '**/api/artifacts/*/proposals/*/commit'
      await page.route(endpoint, async (route) => {
        if (route.request().method() !== 'POST') return route.continue()
        const response = await route.fetch()
        commitCodes.push(response.status())
        if (commitCodes.length === 1) await route.abort('connectionreset')
        else await route.fulfill({ response })
      })
      const confirm = modal.getByRole('button', { name: '저장 확정' })
      await confirm.click()
      await expect(
        modal.getByText('저장 결과를 확인하지 못했어요. 다시 시도해 주세요.'),
      ).toBeVisible()
      await confirm.press('Enter')
      await expect(modal).toBeHidden()
      await page.unroute(endpoint)
      expect(commitCodes).toEqual([201, 200])
      await expect(
        artifactViewerPanel(page, name).getByText('담당자 김하늘 · 12월 21일'),
      ).toBeVisible()
      const versions = await getJson<{ items: unknown[]; current: { version_number: number } }>(
        api,
        API_BASE + '/api/artifacts/' + left.artifact_id + '/versions',
      )
      expect(versions.items).toHaveLength(2)
      expect(versions.current.version_number).toBe(2)
      const saved = await api.get(API_BASE + '/api/artifacts/' + left.artifact_id + '/download')
      expect((await saved.body()).toString()).toBe(
        '# 원본 보존 확인\r\n\r\n담당자 김하늘 · 12월 21일\r\n',
      )
      await edit.click()
      await expect(input).toContainText('김하늘')
      await input.click()
      await input.press('ControlOrMeta+a')
      await input.press('ArrowLeft')
      await input.press('Shift+End')
      await modal.getByRole('button', { name: '선택한 부분을 채팅에서 수정' }).click()
      await expect(page.getByText('선택한 범위 · working-copy.md v2')).toBeVisible()
      await waitForAcceptedRunStart(page, setup.conversationId, () =>
        sendMessage(page, 'E2E_WORKING_DOC_EDIT 선택한 제목만 행사 안내로 변경해 주세요.'),
      )
      const draft = page.getByRole('button', { name: '제안 검토' })
      await expect(draft).toBeVisible({ timeout: 25000 })
      const previews: number[] = []
      page.on('response', (response) => {
        if (
          /\/proposals\/[^/]+\/preview$/.test(new URL(response.url()).pathname) &&
          response.request().method() === 'GET'
        )
          previews.push(response.status())
      })
      await draft.click()
      await expect(modal.getByText(/행사 안내/)).toBeVisible()
      await modal.getByRole('button', { name: '저장 확정' }).click()
      await expect(page.getByText('작업 문서 · working-copy.md v3')).toBeVisible()
      expect(previews).toEqual([200])
      const third = await api.get(API_BASE + '/api/artifacts/' + left.artifact_id + '/download')
      expect((await third.body()).toString()).toBe(
        '# 행사 안내\r\n\r\n담당자 김하늘 · 12월 21일\r\n',
      )
      const caps = await getJson<{ conversions?: Record<string, string[]> }>(
        api,
        API_BASE + '/api/documents/capabilities',
      )
      if (caps.conversions?.md?.includes('docx')) {
        await waitForAcceptedRunStart(page, setup.conversationId, () =>
          sendMessage(page, 'E2E_WORKING_DOC_CONVERT 현재 작업 문서를 Word로 변환해 주세요.'),
        )
        const convert = page.getByRole('button', { name: '변환 검토' })
        await expect(convert).toBeVisible({ timeout: 25000 })
        await convert.click()
        await expect(modal.getByText('working-copy.docx')).toBeVisible()
        await modal.getByRole('button', { name: '변환본 만들기' }).click()
        await expect(convert).not.toBeVisible()
        await waitForArtifactByName(api, setup.conversationId, 'working-copy.docx')
        await expect(page.getByText('작업 문서 · working-copy.md v3')).toBeVisible()
        const conversion = page.getByRole('dialog').last()
        await openDocumentTools(artifactViewerPanel(page, name))
        const fromMenu = artifactViewerPanel(page, name).getByRole('button', {
          name: '변환 · DOCX',
        })
        await expect(fromMenu).toBeVisible()
        await fromMenu.click()
        await expect(conversion.getByText('변환 · DOCX')).toBeVisible()
        await conversion.getByRole('button', { name: '취소', exact: true }).click()
        await expect(conversion).not.toBeVisible()
        await fromMenu.click()
        await conversion.getByRole('button', { name: '변환본 만들기' }).click()
        await expect(
          conversion.getByText('변환본을 새 파일로 저장했어요. 원본은 그대로 남아 있어요.'),
        ).toBeVisible({ timeout: 20000 })
        await expect(wordText(conversion, '행사 안내')).toBeVisible()
        await page.keyboard.press('Escape')
        await expect(conversion).not.toBeVisible()
      }
      if (test.info().config.metadata.hangulImport) {
        const panel = artifactViewerPanel(page, name)
        await openDocumentTools(panel)
        await expect(panel.getByRole('button', { name: '변환 · HWPX' })).toBeVisible()
        const count = await countArtifacts('working-copy.docx')
        const bytes = await convertWorkingFile(
          page,
          name,
          3,
          'E2E_WORKING_MDHANGUL 이 원문을 한글로 바꿔 주세요.',
          'working-copy.hwpx',
        )
        const zip = await JSZip.loadAsync(bytes)
        const xml = await requiredPart(zip, 'Contents/section0.xml').async('string')
        expect(xml).toContain('행사 안내')
        expect(xml).toContain('김하늘')
        expect(await countArtifacts('working-copy.docx')).toBe(count)
      }
      await page.getByRole('button', { name: '연결 해제', exact: true }).click()
      await expect(page.getByText('작업 문서 · working-copy.md v3')).toBeHidden()
    } else {
      await expect(page.getByText('편집기를 열지 못했어요. 문서를 다시 열어 주세요.')).toBeVisible()
      await expect(artifactViewerPanel(page, name).getByText('원본 보존 확인')).toBeVisible()
    }
    expect(await (await api.get(API_BASE + source.url)).body()).toEqual(bytes)
  })

  async function countArtifacts(name: string) {
    const items = await getJson<ArtifactRow[]>(
      api,
      API_BASE + '/api/conversations/' + setup.conversationId + '/artifacts',
    )
    return items.filter((item) => item.display_name === name).length
  }

  async function convertWorkingFile(
    page: Page,
    name: string,
    version: number,
    request: string,
    expected: string,
    connection: 'connect' | 'reuse' = 'connect',
  ) {
    const panel = artifactViewerPanel(page, name)
    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
    await expect(composer).toBeVisible({ timeout: UI_TIMEOUT_MS })
    await expect(composer).toBeEnabled({ timeout: UI_TIMEOUT_MS })
    if (!name.endsWith('.md')) {
      await openDocumentTools(panel)
      if (connection === 'connect') {
        await panel.getByRole('button', { name: '이 문서로 대화', exact: true }).click()
      }
      const connected = panel.getByRole('button', {
        name: '대화에 연결됨 · v' + version,
        exact: true,
      })
      await expect(connected).toBeVisible()
      await expect(connected).toBeDisabled()
    }
    const source = page.getByText('작업 문서 · ' + name + ' v' + version)
    await expect(source).toBeVisible()
    const run = await waitForAcceptedRunStart(page, setup.conversationId, () =>
      sendMessage(page, request),
    )
    await waitForRunStatus(
      api,
      setup.conversationId,
      run,
      'completed',
      expected.endsWith('.pdf') ? 105000 : 20000,
    )
    const review = page.getByRole('button', { name: '변환 검토' })
    await expect(review).toBeVisible({ timeout: 25000 })
    const [previewResponse] = await Promise.all([
      page.waitForResponse(
        (r) => r.url().includes('/proposals/') && new URL(r.url()).pathname.endsWith('/preview'),
      ),
      review.click(),
    ])
    if (expected.endsWith('.pdf')) {
      expect(previewResponse.headers()['content-type']).toBe('application/pdf')
      const dialog = page.getByRole('dialog').last()
      await expect(dialog.getByTestId('pdf-page')).toBeVisible({ timeout: 15000 })
      if (name.endsWith('.pptx')) {
        const next = dialog.getByRole('button', { name: '다음 페이지' })
        const previous = dialog.getByRole('button', { name: '이전 페이지' })
        await expect(previous).toBeDisabled()
        for (const [index, amount] of ['130건', '85건', '36건'].entries()) {
          if (index) await next.click()
          await expect(dialog.getByText(index + 1 + ' / 3', { exact: true })).toBeVisible()
          await expect(dialog.getByTestId('pdf-text')).toContainText(amount)
          await expect
            .poll(() => visibleCanvasPixelCount(dialog.getByTestId('pdf-page')))
            .toBeGreaterThan(100)
        }
        await expect(next).toBeDisabled()
        await previous.click()
        await expect(dialog.getByTestId('pdf-text')).toContainText('85건')
      }
    }
    if (expected.endsWith('.hwpx')) {
      expect(previewResponse.headers()['content-type']).toBe('application/x-hwpx')
    }
    const dialog = page.getByRole('dialog').last()
    await expect(
      dialog.getByText(expected, { exact: /\.(docx|hwpx?)$/i.test(expected) }),
    ).toBeVisible()
    if (/\.hwpx?$/i.test(expected)) {
      const preview = dialog.getByRole('img', { name: expected })
      await expect(preview).toBeVisible()
      await expect
        .poll(() => preview.evaluate((el) => (el as HTMLImageElement).naturalWidth))
        .toBeGreaterThan(0)
    }
    const [confirmed] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/commit') && r.request().method() === 'POST'),
      dialog.getByRole('button', { name: '변환본 만들기' }).click(),
    ])
    expect(confirmed.status()).toBe(201)
    const file = await confirmed.json()
    expect(file.version_number).toBe(1)
    await expect(review).not.toBeVisible()
    await expect(source).toBeVisible()
    const download = await api.get(API_BASE + '/api/artifacts/' + file.artifact_id + '/download')
    expect(download.status()).toBe(200)
    return download.body()
  }

  test('refuses Office, Hangul and PDF work @no-document-engines', async () => {
    const { generation = [], editors } = await getJson<{
      generation?: string[]
      editors?: Record<string, unknown>
    }>(api, API_BASE + '/api/documents/capabilities')
    expect(generation).toEqual([])
    expect(editors?.pdf).toBeUndefined()
    const table = { headers: ['담당자', '건수'], rows: [['김하늘', '120']] }
    const tables = [{ after_paragraph: 1, ...table }]
    const slides = [{ title: '서울', lines: ['120건'] }]
    for (const [path, content] of [
      ['generate-office', { document: { kind: 'docx', paragraphs: ['서울 120건'] } }],
      ['generate-office', { document: { kind: 'docx', paragraphs: ['첫 번째 지점'], tables } }],
      ['generate-office', { document: { kind: 'pptx', slides } }],
      ['generate-office', { document: { kind: 'xlsx', sheet: '지역별', rows: [['서울', 120]] } }],
      ['generate-hwpx', { paragraphs: ['담당자 김하늘'] }],
      ['generate-hwpx', { paragraphs: ['12월 18일'], ...table }],
    ] as const) {
      const response = await api.post(API_BASE + '/api/documents/' + path, {
        headers: setup.csrfHeaders,
        data: {
          title: '출고 자료',
          target_conversation_id: setup.conversationId,
          request_id: randomUUID(),
          ...content,
        },
      })
      expect(response.status(), await response.text()).toBe(503)
    }
    const { copy } = await copyRotatedPdf()
    expect(copy.status(), await copy.text()).toBe(422)
  })

  test('publishes verified Office files @document-engines', async ({ page }) => {
    const printing = test.info().config.metadata.officePrint === true
    test.setTimeout(printing ? 330000 : 120000)
    const { generation } = await getJson<{ generation?: string[] }>(
      api,
      API_BASE + '/api/documents/capabilities',
    )
    const charts = test.info().config.metadata.sheetCharts === true
    const specs = [
      { kind: 'docx', paragraphs: ['서울 120건', '확인일 12월 18일'] },
      {
        kind: 'pptx',
        slides: [
          { title: '서울', lines: ['120건'] },
          {
            title: '대전',
            lines: ['85건'],
            ...(test.info().config.metadata.slides
              ? {
                  chart: {
                    name: '수량',
                    categories: ['서울', '대전', '부산'],
                    values: [120, 85, 36],
                  },
                }
              : {}),
          },
          { title: '부산', lines: ['36건'] },
        ],
      },
      charts
        ? {
            kind: 'xlsx',
            sheet: '지역별',
            chart: { title: '출고 현황', series: 2, end_row: 4 },
            rows: [
              ['지역', '건수', '단가', '금액'],
              ['서울', 120, 1000, { formula: 'B2*C2' }],
              ['대전', 85, 1000, { formula: 'B3*C3' }],
              ['부산', 36, 1000, { formula: 'B4*C4' }],
              ['합계', { formula: 'SUM(B2:B4)' }, null, { formula: 'SUM(D2:D4)' }],
            ],
          }
        : {
            kind: 'xlsx',
            sheet: '지역별',
            rows: [
              ['지역', '건수'],
              ['서울', 120],
              ['대전', 85],
              ['부산', 36],
              ['합계', { formula: 'SUM(B2:B4)' }],
            ],
          },
    ]
    const url = API_BASE + '/api/documents/generate-office'
    for (const document of specs) {
      const data = {
        title: printing && document.kind === 'pptx' ? '출고 발표' : '출고 자료',
        target_conversation_id: setup.conversationId,
        request_id: randomUUID(),
        document,
      }
      const response = await api.post(url, { headers: setup.csrfHeaders, data })
      expect(generation).toContain(document.kind)
      expect(response.status(), await response.text()).toBe(201)
      const result = await response.json()
      expect(result.version_number).toBe(1)
      expect(await postJson(api, url, setup.csrfHeaders, data)).toEqual(result)
      const name = data.title + '.' + document.kind
      await page.goto(`/agents/${setup.agentId}/conversations/${setup.conversationId}`)
      await expect(page.getByText('Document Artifact Viewer E2E').first()).toBeVisible()
      await openArtifactViewer(page, name)
      const panel = artifactViewerPanel(page, name)
      if (document.kind === 'pptx') {
        const canvas = panel.getByTestId('pptx-preview-canvas')
        await expect(canvas).toBeVisible({ timeout: 30000 })
        await expect
          .poll(() => visibleCanvasPixelCount(canvas), { timeout: 30000 })
          .toBeGreaterThan(100)
        if (test.info().config.metadata.slides) {
          await expect(canvas).toHaveAttribute('data-renderer', 'isolated')
          const frame = panel.locator('iframe[sandbox="allow-scripts"]')
          await expect(frame).toHaveCount(1)
          const first = await canvas.evaluate((el) => (el as HTMLCanvasElement).toDataURL())
          const next = panel.getByRole('button', { name: '다음 페이지' })
          const previous = panel.getByRole('button', { name: '이전 페이지' })
          await next.click()
          await expect(previous).toBeEnabled()
          await expect
            .poll(() =>
              canvas.evaluate(
                (el, before) => (el as HTMLCanvasElement).toDataURL() !== before,
                first,
              ),
            )
            .toBe(true)
          await expect
            .poll(() =>
              canvas.evaluate((element) => {
                const c = element as HTMLCanvasElement
                const ctx = c.getContext('2d')
                if (!ctx) return []
                const data = ctx.getImageData(0, 0, c.width, c.height).data
                return [0.19, 0.42, 0.66].map((ratio) => {
                  let height = 0
                  for (let y = Math.round(c.height * 0.3); y < c.height * 0.8; y++) {
                    const i = 4 * (y * c.width + Math.round(c.width * ratio))
                    if (data[i] > data[i + 1] + 75 && data[i] > data[i + 2] + 75) height++
                  }
                  return Math.round((height * 100) / c.height)
                })
              }),
            )
            .toEqual([expect.closeTo(36, -1), expect.closeTo(25, -1), expect.closeTo(11, -1)])
          await previous.click()
          await expect(previous).toBeDisabled()
          await expect
            .poll(() =>
              canvas.evaluate(
                (el, before) => (el as HTMLCanvasElement).toDataURL() === before,
                first,
              ),
            )
            .toBe(true)
        }
      } else {
        await expect(
          document.kind === 'docx'
            ? wordText(panel, '서울 120건')
            : panel.getByText('부산').first(),
        ).toBeVisible({ timeout: 30000 })
      }
      if (charts && document.kind === 'xlsx') {
        await checkChart(page, ['120', '1,000', '85', '1,000', '36', '1,000'])
      }
      await screenshot(page, captureDir, 'genoffice-' + document.kind + '.png')
      await openDocumentTools(panel)
      const open = panel.getByRole('button', { name: '항목 편집' })
      const modal = page.getByRole('dialog').last()
      const [before, after] =
        document.kind === 'xlsx'
          ? ['120', '130']
          : document.kind === 'pptx'
            ? ['120건', '130건']
            : ['서울 120건', '서울 130건']
      await open.click()
      await modal.locator('input[value="' + before + '"]').fill(after)
      if (charts && document.kind === 'xlsx') {
        const prices = modal.locator('input[value="1000"]')
        await expect(prices).toHaveCount(3)
        await prices.nth(1).fill('900')
      }
      for (const width of [390, 1440]) {
        await page.setViewportSize({ width, height: 850 })
        await expect(modal.locator('input[value="' + after + '"]')).toBeVisible()
        expect(await modal.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
      }
      await modal.getByRole('button', { name: '변경 검토' }).click()
      await expect(modal.getByText(after, { exact: true })).toBeVisible({ timeout: 30000 })
      await modal.getByRole('button', { name: '저장 확정' }).click()
      await expect(modal).not.toBeVisible()
      await openDocumentTools(panel)
      await open.click()
      await expect(modal.locator('input[value="' + after + '"]')).toBeVisible()
      await modal.getByRole('button', { name: '취소', exact: true }).click()
      if (document.kind === 'docx') {
        await expect(wordText(panel, after)).toBeVisible({ timeout: 30000 })
        await expect(wordText(panel, before)).toHaveCount(0)
      }
      await openDocumentTools(panel)
      const pdfButton = panel.getByRole('button', { name: '변환 · PDF', exact: true })
      await expect(pdfButton).toHaveCount(printing ? 1 : 0)
      if (printing && document.kind === 'pptx') {
        const pdf = await convertWorkingFile(
          page,
          name,
          2,
          'E2E_WORKING_PRINTFORM 수정한 발표 자료를 PDF로 바꿔 주세요.',
          data.title + '.pdf',
        )
        expect(pdf.toString('ascii', 0, 5)).toBe('%PDF-')
      }
      if (printing && document.kind === 'xlsx') {
        await pdfButton.click()
        await expect(modal.getByText(/그림이 여백에 맞게/)).toBeVisible()
        const [printed] = await Promise.all([
          page.waitForResponse(
            (r) => r.url().endsWith('/api/documents/convert') && r.request().method() === 'POST',
            { timeout: 105000 },
          ),
          modal.getByRole('button', { name: '변환본 만들기' }).click(),
        ])
        expect(printed.status(), await printed.text()).toBe(201)
        const receipt = await printed.json()
        expect(receipt.version_number).toBe(1)
        expect(receipt.artifact_id).not.toBe(result.artifact_id)
        const output = await api.get(
          API_BASE + '/api/artifacts/' + receipt.artifact_id + '/download',
        )
        expect(output.status()).toBe(200)
        expect((await output.body()).toString('ascii', 0, 5)).toBe('%PDF-')
        await expect(modal.getByTestId('pdf-page')).toBeVisible({ timeout: 15000 })
        if (charts) {
          try {
            await expect(modal.getByTestId('pdf-text')).toContainText('242500')
            await expect
              .poll(() => printedChart(modal.getByTestId('pdf-page'), captureDir), {
                timeout: 20000,
              })
              .toBe(true)
          } finally {
            await screenshot(page, captureDir, 'printed-excel.png')
          }
        }
        await modal.getByRole('button', { name: '닫기', exact: true }).last().click()
        await expect(modal).not.toBeVisible()
      }
      if (document.kind === 'docx' && !test.info().config.metadata.hangulImport) {
        await openDocumentTools(panel)
        await expect(panel.getByRole('button', { name: '변환 · HWPX' })).toHaveCount(0)
      }
      if (document.kind === 'docx' && test.info().config.metadata.hangulImport) {
        await openDocumentTools(panel)
        await expect(panel.getByRole('button', { name: '변환 · HWPX' })).toBeVisible()
        const report = await convertWorkingFile(
          page,
          name,
          2,
          'E2E_WORKING_REPORT 수정한 보고서를 한글 파일로 바꿔 주세요.',
          data.title + '.hwpx',
        )
        const zip = await JSZip.loadAsync(report)
        const body = await requiredPart(zip, 'Contents/section0.xml').async('string')
        expect(body).toContain('서울 130건')
        expect(body).not.toContain('서울 120건')
      }
      if (charts && document.kind === 'xlsx') {
        for (const width of [390, 1440]) {
          await page.setViewportSize({ width, height: 850 })
          await checkChart(page, ['130', '1,000', '85', '900', '36', '1,000'])
        }
      }
      if (document.kind === 'xlsx') {
        if (charts) {
          const xlsx = await api.get(
            API_BASE + '/api/artifacts/' + result.artifact_id + '/download',
          )
          expect(xlsx.status()).toBe(200)
          const workbook = await JSZip.loadAsync(await xlsx.body())
          const source = await requiredPart(workbook, 'xl/worksheets/sheet1.xml').async('string')
          expect(source).toContain('<v>242500</v>')
          expect(source).toContain('orientation="landscape"')
          expect(source).toContain('fitToPage="1"')
          const graph = await requiredPart(workbook, 'xl/charts/chart1.xml').async('string')
          expect(graph).toContain('<c:v>130</c:v>')
          expect(graph).toContain('<c:v>900</c:v>')
          expect(graph).not.toContain('<c:v>120</c:v>')
        }
        const csv = await convertWorkingFile(
          page,
          name,
          2,
          'E2E_WORKING_SHEET 수정한 시트를 CSV로 변환해 주세요.',
          '합계,251',
        )
        expect(csv.toString()).toBe(
          charts
            ? '\ufeff지역,건수,단가,금액\r\n서울,130,1000,130000\r\n대전,85,900,76500\r\n부산,36,1000,36000\r\n합계,251,,242500\r\n'
            : '\ufeff지역,건수\r\n서울,130\r\n대전,85\r\n부산,36\r\n합계,251\r\n',
        )
      }
    }
  })

  function requiredPart(archive: JSZip, name: string) {
    const part = archive.file(name)
    if (!part) throw Error('Missing slide part ' + name)
    return part
  }

  test('preserves two ordered tables and pictures from Word through Hangul and back @document-engines', async ({
    page,
  }) => {
    test.setTimeout(95000)
    const url = API_BASE + '/api/documents/generate-office'
    const source = await api.post(url, {
      headers: setup.csrfHeaders,
      data: {
        target_conversation_id: setup.conversationId,
        request_id: randomUUID(),
        title: '거래 명세',
        document: {
          kind: 'docx',
          paragraphs: ['첫 번째 지점', '두 번째 지점', '검토 완료'],
          tables: [
            { after_paragraph: 1, headers: ['지역', '담당자'], rows: [['서울', '김하늘']] },
            { after_paragraph: 2, headers: ['지역', '담당자'], rows: [['대전', '김하늘']] },
          ],
        },
      },
    })
    const config = test.info().config.metadata
    expect(source.status(), await source.text()).toBe(201)
    if (!config.hangulImport) return
    const getFile = async (id: string) => {
      const res = await api.get(API_BASE + '/api/artifacts/' + id + '/download')
      expect(res.status()).toBe(200)
      return res.body()
    }
    const zip = await JSZip.loadAsync(await getFile((await source.json()).artifact_id))
    await page.goto(`/agents/${setup.agentId}/conversations/${setup.conversationId}`)
    const pictures = await page.evaluate(() => {
      const c = document.createElement('canvas')
      c.width = 160
      c.height = 42
      const ctx = c.getContext('2d')
      if (!ctx) throw Error('No canvas')
      return ['blue', 'green'].map((fill) => {
        ctx.fillStyle = fill
        ctx.fillRect(0, 0, 160, 42)
        return c.toDataURL('image/png').split(',')[1]
      })
    })
    const xml = 'word/document.xml',
      rel = 'word/_rels/document.xml.rels',
      types = '[Content_Types].xml'
    const body = await requiredPart(zip, xml).async('string')
    expect(body).toMatch(/첫 번째 지점[\s\S]+서울[\s\S]+두 번째 지점[\s\S]+대전[\s\S]+검토 완료/)
    expect(body.match(/<w:tbl[ >]/g)).toHaveLength(2)
    await openArtifactViewer(page, '거래 명세.docx')
    const generated = artifactViewerPanel(page, '거래 명세.docx')
    await expect(wordText(generated, '검토 완료')).toBeVisible({ timeout: 15000 })
    if (config.word) {
      const tables = generated.getByTestId('word-body').contentFrame().locator('table')
      await expect(tables).toHaveCount(2)
      await expect(tables.nth(0)).toContainText('서울')
      await expect(tables.nth(1)).toContainText('대전')
    }
    await screenshot(page, captureDir, 'placed-word-tables.png')
    let links = await requiredPart(zip, rel).async('string')
    const ct = await requiredPart(zip, types).async('string')
    if (!ct.includes('Extension="png"'))
      zip.file(
        types,
        ct.replace('</Types>', '<Default Extension="png" ContentType="image/png"/></Types>'),
      )
    const items = pictures.map((base64, i) => {
      zip.file('word/media/mark' + i + '.png', Buffer.from(base64, 'base64'))
      links = links.replace(
        '</Relationships>',
        `<Relationship Id="rPic${i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="media/mark${i}.png"/></Relationships>`,
      )
      return `<w:p><w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><wp:extent cx="1524000" cy="400050"/><wp:docPr id="${99 + i}" name="Mark"/><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:pic xmlns:pic="http://schemas.openxmlformats.org/drawingml/2006/picture"><pic:nvPicPr><pic:cNvPr id="${99 + i}" name="Mark"/><pic:cNvPicPr/></pic:nvPicPr><pic:blipFill><a:blip r:embed="rPic${i}"/><a:stretch><a:fillRect/></a:stretch></pic:blipFill><pic:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="1524000" cy="400050"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></pic:spPr></pic:pic></a:graphicData></a:graphic></wp:inline></w:drawing></w:r></w:p>`
    })
    let index = 0
    zip.file(
      xml,
      body.replace(/<\/w:tbl>/g, (end) => end + items[index++]),
    )
    zip.file(rel, links)
    const buffer = await zip.generateAsync({ type: 'nodebuffer' })
    const name = '지역별 보고서.docx'
    const attach = async (name: string, buffer: Buffer, mimeType: string) => {
      const file = await api.post(API_BASE + '/api/uploads', {
        headers: setup.csrfHeaders,
        multipart: {
          file: {
            name,
            mimeType,
            buffer,
          },
        },
      })
      expect(file.status(), await file.text()).toBe(201)
      const original = (await file.json()).id
      const copy = await postJson<{ artifact_id: string }>(
        api,
        API_BASE + '/api/documents/working-copies',
        setup.csrfHeaders,
        {
          source_attachment_id: original,
          expected_sha256: createHash('sha256').update(buffer).digest('hex'),
          request_id: randomUUID(),
          target_conversation_id: setup.conversationId,
          intent: 'new',
        },
      )
      return { copy, original }
    }
    const { copy, original } = await attach(
      name,
      buffer,
      'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    )
    const convert = async (from: string, to: string) => {
      await page.reload()
      await expect(page.getByText('Document Artifact Viewer E2E').first()).toBeVisible()
      await openArtifactViewer(page, from)
      const panel = artifactViewerPanel(page, from)
      await openDocumentTools(panel)
      await panel.getByRole('button', { name: '변환 · ' + to, exact: true }).click()
      const dialog = page.getByRole('dialog').last()
      await expect(dialog.getByText(/표와 그림을 각각 8개/)).toBeVisible()
      if (to === 'DOCX') await expect(dialog.getByText(/아래 가운데/)).toBeVisible()
      const [response] = await Promise.all([
        page.waitForResponse(
          (r) => r.url().endsWith('/api/documents/convert') && r.request().method() === 'POST',
        ),
        dialog.getByRole('button', { name: '변환본 만들기' }).click(),
      ])
      expect(response.status(), await response.text()).toBe(201)
      const receipt: { artifact_id: string; version_number: number } = await response.json()
      expect(receipt.version_number).toBe(1)
      const files = await getJson<ArtifactRow[]>(
        api,
        API_BASE + '/api/conversations/' + setup.conversationId + '/artifacts',
      )
      const published = files.find((row) => row.id === receipt.artifact_id)
      if (!published) throw Error('Missing converted file')
      const meta = { ...receipt, display_name: published.display_name }
      expect(meta.display_name.endsWith('.' + to.toLowerCase())).toBe(true)
      if (to === 'HWPX') {
        const preview = dialog.getByRole('img', { name: meta.display_name })
        await expect(preview).toBeVisible({ timeout: 15000 })
        const overlap = await preview.evaluate(async (el: HTMLImageElement) => {
          const result = await fetch(el.src)
          const doc = new DOMParser().parseFromString(await result.text(), 'image/svg+xml')
          const pictures = [...doc.querySelectorAll('image')]
          const letters = [...doc.querySelectorAll('text')].filter((t) => t.textContent?.trim())
          return {
            count: pictures.length,
            text: letters.map((t) => t.textContent).join(''),
            covered: pictures.flatMap((pic) => {
              const top = Number(pic.getAttribute('y'))
              const bottom = top + Number(pic.getAttribute('height'))
              return letters
                .filter((t) => {
                  const baseline = Number(t.getAttribute('y'))
                  return baseline > top && baseline < bottom
                })
                .map((t) => t.textContent)
            }),
          }
        })
        expect(overlap.count).toBe(2)
        expect(overlap.text.replace(/\s/g, '')).toMatch(/서울.*두번째지점.*대전.*검토완료/)
        expect(overlap.covered).toEqual([])
      } else {
        await expect(wordText(dialog, '대전')).toBeVisible({ timeout: 15000 })
        if (config.word) {
          const frame = dialog.getByTestId('word-body').contentFrame()
          await expect(frame.locator('table')).toHaveCount(2)
          await expect(frame.locator('img')).toHaveCount(2)
          for (let i = 0; i < 2; i++)
            await expect(frame.locator('img').nth(i)).toHaveAttribute(
              'src',
              'data:image/png;base64,' + pictures[i],
            )
        }
      }
      await screenshot(page, captureDir, 'ordered-report-' + to + '.png')
      return meta
    }
    const hwpx = await convert(name, 'HWPX')
    const middle = await JSZip.loadAsync(await getFile(hwpx.artifact_id))
    const section = await requiredPart(middle, 'Contents/section0.xml').async('string')
    expect(section.match(/<hp:tbl /g)).toHaveLength(2)
    expect(section).toMatch(
      /서울[\s\S]*binaryItemIDRef="image1"[\s\S]*대전[\s\S]*binaryItemIDRef="image2"/,
    )
    for (let i = 0; i < 2; i++)
      expect(await requiredPart(middle, 'BinData/image' + (i + 1) + '.png').async('base64')).toBe(
        pictures[i],
      )
    const word = await convert(hwpx.display_name, 'DOCX')
    expect(new Set([copy.artifact_id, hwpx.artifact_id, word.artifact_id]).size).toBe(3)
    const reopened = await JSZip.loadAsync(await getFile(word.artifact_id))
    const out = await requiredPart(reopened, xml).async('string')
    expect(out).toMatch(/서울[\s\S]*<w:drawing>[\s\S]*대전[\s\S]*<w:drawing>/)
    const counted = '쪽 번호 보고서.hwpx'
    const withNumbers = section.replace(
      '</hp:secPr>',
      '</hp:secPr><hp:ctrl><hp:pageNum pos="BOTTOM_CENTER" formatType="DIGIT" sideChar="-"/></hp:ctrl>',
    )
    expect(withNumbers).not.toBe(section)
    middle.file('Contents/section0.xml', withNumbers)
    const annotated = await middle.generateAsync({ type: 'nodebuffer' })
    const uploaded = await attach(counted, annotated, 'application/x-hwpx')
    const numbered = await convert(counted, 'DOCX')
    const numberedFile = await JSZip.loadAsync(await getFile(numbered.artifact_id))
    expect(await requiredPart(numberedFile, 'word/footer1.xml').async('string')).toContain(' PAGE ')
    expect(await getFile(uploaded.copy.artifact_id)).toEqual(annotated)
    expect(await getFile(copy.artifact_id)).toEqual(buffer)
    expect(await (await api.get(API_BASE + '/api/uploads/' + original)).body()).toEqual(buffer)
  })

  for (const shared of [false, true])
    test(
      'replaces one ' +
        (shared ? 'shared' : 'unshared') +
        ' slide picture without changing layout or original bytes @document-engines',
      async ({ page }) => {
        const images = await page.evaluate(() => {
          const canvas = document.createElement('canvas')
          canvas.width = 60
          canvas.height = 40
          const ctx = canvas.getContext('2d')
          if (!ctx) throw Error('Canvas unavailable')
          return ['red', 'blue'].map((fill) => {
            ctx.fillStyle = fill
            ctx.fillRect(0, 0, 60, 40)
            return canvas.toDataURL('image/png').split(',')[1]
          })
        })
        expect(images[0]).not.toEqual(images[1])
        const apiUrl = API_BASE + '/api/documents/generate-office'
        const data = {
          title: shared ? '공유 그림 검수' : '도표 검수',
          target_conversation_id: setup.conversationId,
          request_id: randomUUID(),
          document: {
            kind: 'pptx',
            slides: Array.from({ length: shared ? 2 : 1 }, (_, i) => ({
              title: '도표 ' + (i + 1),
              lines: ['그림을 확인하세요'],
            })),
          },
        }
        const created = await api.post(apiUrl, { headers: setup.csrfHeaders, data })
        expect(created.status()).toBe(201)
        const id = (await created.json()).artifact_id
        const zip = await JSZip.loadAsync(
          await (await api.get(API_BASE + '/api/artifacts/' + id + '/download')).body(),
        )
        const path = 'ppt/slides/slide1.xml',
          media = 'ppt/media/thumb.png',
          rels = 'ppt/slides/_rels/slide1.xml.rels'

        const ct = await requiredPart(zip, '[Content_Types].xml').async('string')
        const picture =
          '<p:pic><p:nvPicPr><p:cNvPr id="900" name="Chart"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:embed="rId900"/><a:stretch><a:fillRect/></a:stretch></p:blipFill><p:spPr><a:xfrm><a:off x="1100000" y="2500000"/><a:ext cx="1800000" cy="1200000"/></a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'
        const secondRels = rels.replace('slide1', 'slide2')
        for (const slide of shared ? [1, 2] : [1]) {
          const part = path.replace('slide1', 'slide' + slide)
          const rel = slide === 1 ? rels : secondRels
          const xml = await requiredPart(zip, part).async('string')
          const r = await requiredPart(zip, rel).async('string')
          zip.file(part, xml.replace('</p:spTree>', picture + '</p:spTree>'))
          zip.file(
            rel,
            r.replace(
              '</Relationships>',
              '<Relationship Id="rId900" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/thumb.png"/></Relationships>',
            ),
          )
        }
        if (!ct.includes('Extension="png"'))
          zip.file(
            '[Content_Types].xml',
            ct.replace('</Types>', '<Default Extension="png" ContentType="image/png"/></Types>'),
          )
        zip.file(media, Buffer.from(images[0], 'base64'))
        const buffer = await zip.generateAsync({ type: 'nodebuffer', compression: 'DEFLATE' })
        const name = shared ? '공유 그림.pptx' : '검수용 그림.pptx'
        const upload = await api.post(API_BASE + '/api/uploads', {
          headers: setup.csrfHeaders,
          multipart: {
            file: {
              name,
              mimeType: 'application/vnd.openxmlformats-officedocument.presentationml.presentation',
              buffer,
            },
          },
        })
        expect(upload.status(), await upload.text()).toBe(201)
        const source = (await upload.json()).id
        const copy = await api.post(API_BASE + '/api/documents/working-copies', {
          headers: setup.csrfHeaders,
          data: {
            source_attachment_id: source,
            target_conversation_id: setup.conversationId,
            request_id: randomUUID(),
            intent: 'new',
            expected_sha256: createHash('sha256').update(buffer).digest('hex'),
          },
        })
        expect(copy.status(), await copy.text()).toBe(201)
        const savedId = (await copy.json()).artifact_id
        await page.goto(`/agents/${setup.agentId}/conversations/${setup.conversationId}`)
        await expect(page.getByText('Document Artifact Viewer E2E').first()).toBeVisible()
        await openArtifactViewer(page, name)
        const panel = artifactViewerPanel(page, name)
        await openDocumentTools(panel)
        await panel.getByRole('button', { name: '항목 편집' }).click()
        const dialog = page.getByRole('dialog').last()
        await dialog
          .getByLabel(shared ? '2번 슬라이드 그림 900 교체' : '1번 슬라이드 그림 900 교체')
          .setInputFiles({
            name: 'new.png',
            mimeType: 'image/png',
            buffer: Buffer.from(images[1], 'base64'),
          })
        await expect(dialog.getByAltText('교체할 그림')).toBeVisible()
        await dialog.getByRole('button', { name: '변경 검토' }).click()
        await expect(dialog.getByRole('button', { name: '저장 확정' })).toBeVisible({
          timeout: 30000,
        })
        await expect(dialog.getByAltText('원래 그림')).toBeVisible()
        await expect(dialog.getByAltText('교체할 그림')).toBeVisible()
        if (shared) await expect(dialog.getByText(/2번 슬라이드 · 그림 900/)).toBeVisible()
        await dialog.getByRole('button', { name: '저장 확정' }).click()
        await expect(dialog).not.toBeVisible()
        const output = await JSZip.loadAsync(
          await (await api.get(API_BASE + '/api/artifacts/' + savedId + '/download')).body(),
        )
        const newPath = shared
          ? 'ppt/media/replacement-' +
            createHash('sha256').update(Buffer.from(images[1], 'base64')).digest('hex') +
            '.png'
          : media
        expect(await requiredPart(output, newPath).async('base64')).toBe(images[1])
        if (shared)
          expect(await requiredPart(output, secondRels).async('string')).toContain(
            newPath.substring(4),
          )
        for (const file of Object.values(zip.files)) {
          if (!file.dir && file.name !== (shared ? secondRels : media))
            expect(await requiredPart(output, file.name).async('base64')).toBe(
              await file.async('base64'),
            )
        }
        expect(await (await api.get(API_BASE + '/api/uploads/' + source)).body()).toEqual(buffer)
        await expect(panel.getByTestId('pptx-preview-canvas')).toBeVisible()
        await openDocumentTools(panel)
        await panel.getByRole('button', { name: '항목 편집' }).click()
        await expect(dialog.getByAltText('원래 그림')).toHaveCount(shared ? 2 : 1)
        await dialog.getByRole('button', { name: '취소', exact: true }).click()
      },
    )

  test('edits only the selected HWPX cell when two names match @document-engines', async ({
    page,
  }) => {
    test.setTimeout(150000)
    const { generation } = await getJson<{ generation?: string[] }>(
      api,
      API_BASE + '/api/documents/capabilities',
    )
    const data = {
      title: '접수 대장',
      target_conversation_id: setup.conversationId,
      request_id: randomUUID(),
      paragraphs: ['12월 18일'],
      headers: ['담당자', '건수', '단가', '금액'],
      rows: [
        ['김하늘', '120', '1000', '120000'],
        ['김하늘', '121', '1000', '121000'],
        ['합계', '241', '', '241000'],
      ],
    }
    const response = await api.post(API_BASE + '/api/documents/generate-hwpx', {
      headers: setup.csrfHeaders,
      data,
    })
    expect(generation).toContain('hwpx')
    expect(response.status(), await response.text()).toBe(201)
    await page.goto(`/agents/${setup.agentId}/conversations/${setup.conversationId}`)
    await expect(page.getByText('Document Artifact Viewer E2E').first()).toBeVisible()
    const name = data.title + '.hwpx'
    await openArtifactViewer(page, name)
    const panel = artifactViewerPanel(page, name)
    await expect(panel.getByRole('img', { name })).toBeVisible({ timeout: 30000 })
    await openDocumentTools(panel)
    const button = panel.getByRole('button', { name: '항목 편집' })
    await button.click()
    const dialog = page.getByRole('dialog').last()
    const first = dialog.getByRole('textbox', { name: '표 1 · 2행 1열' })
    const second = dialog.getByRole('textbox', { name: '표 1 · 3행 1열' })
    await expect(first).toHaveValue('김하늘')
    await expect(second).toHaveValue('김하늘')
    await second.fill('박지수')
    await dialog.getByRole('button', { name: '변경 검토' }).click()
    await expect(dialog.getByText('박지수')).toBeVisible()
    await expect(dialog.getByText('표 1 · 2행 1열')).toHaveCount(0)
    const done = page.waitForResponse(
      (r) => r.url().endsWith('/commit') && r.request().method() === 'POST',
    )
    await dialog.getByRole('button', { name: '저장 확정' }).click()
    expect((await done).status()).toBe(201)
    await expect(dialog).not.toBeVisible()
    await expect(panel.getByRole('img', { name })).toBeVisible({ timeout: 30000 })
    await openDocumentTools(panel)
    await button.click()
    await expect(first).toHaveValue('김하늘')
    await expect(second).toHaveValue('박지수')
    await expect(dialog.getByRole('textbox', { name: '표 1 · 4행 3열' })).toHaveValue('')
    await dialog.getByRole('button', { name: '취소', exact: true }).click()
    if (test.info().config.metadata.requireEngines) {
      await openDocumentTools(panel)
      await expect(panel.getByRole('button', { name: '변환 · DOCX' })).toBeVisible()
      const word = await convertWorkingFile(
        page,
        name,
        2,
        'E2E_WORKING_FORMWORD 이 한글 양식을 Word로 바꿔 주세요.',
        data.title + '.docx',
      )
      const wordZip = await JSZip.loadAsync(word)
      const body = await requiredPart(wordZip, 'word/document.xml').async('string')
      expect(body).toContain('김하늘')
      expect(body).toContain('박지수')
      expect(body.match(/<w:tc>/g)).toHaveLength(16)
      if (test.info().config.metadata.hangulPdf) {
        await openDocumentTools(panel)
        await expect(panel.getByRole('button', { name: '변환 · PDF' })).toBeVisible()
        const pdf = await convertWorkingFile(
          page,
          name,
          2,
          'E2E_WORKING_PRINTFORM 수정한 한글 양식을 PDF로 변환해 주세요.',
          data.title + '.pdf',
          'reuse',
        )
        expect(pdf.toString('ascii', 0, 5)).toBe('%PDF-')
      } else {
        await openDocumentTools(panel)
        await expect(panel.getByRole('button', { name: '변환 · PDF' })).toHaveCount(0)
      }
      const legacy = data.title + '.hwp'
      const hwp = await convertWorkingFile(
        page,
        name,
        2,
        'E2E_WORKING_HANGUL 수정한 양식을 HWP로 변환해 주세요.',
        legacy,
        'reuse',
      )
      expect(hwp.subarray(0, 8).toString('hex')).toBe('d0cf11e0a1b11ae1')
      await panel.getByRole('button', { name: '패널 닫기' }).click()
      await expect(panel).not.toBeVisible()
      await expect(page.locator('textarea[data-moldy-composer-input="true"]').last()).toBeEnabled()
      await openArtifactViewer(page, legacy)
      await expect(
        artifactViewerPanel(page, legacy).getByRole('img', { name: legacy, exact: true }),
      ).toBeVisible({ timeout: 30000 })
      await checkPreviewZoom(artifactViewerPanel(page, legacy))
      await openDocumentTools(artifactViewerPanel(page, legacy))
      await expect(
        artifactViewerPanel(page, legacy).getByRole('button', { name: '변환 · DOCX' }),
      ).toBeVisible()
      const count = await countArtifacts(name)
      const imported = await convertWorkingFile(
        page,
        legacy,
        1,
        'E2E_WORKING_HWPWORD HWP 파일을 Word로 만들어 주세요.',
        data.title + '.docx',
      )
      const converted = await requiredPart(
        await JSZip.loadAsync(imported),
        'word/document.xml',
      ).async('string')
      expect(converted).toContain('김하늘')
      expect(converted).toContain('박지수')
      expect(converted.match(/<w:tc>/g)).toHaveLength(16)
      expect(await countArtifacts(name)).toBe(count)
      const restored = await convertWorkingFile(
        page,
        legacy,
        1,
        'E2E_WORKING_LEGACY 이 파일을 HWPX로 변환해 주세요.',
        name,
        'reuse',
      )
      const zip = await JSZip.loadAsync(restored)
      const xml = await requiredPart(zip, 'Contents/section0.xml').async('string')
      expect(xml).toContain('김하늘')
      expect(xml).toContain('박지수')
    }
  })

  test('saves only the selected worksheet as a separate CSV @document-engines', async ({
    page,
  }) => {
    const XLSX = await import('xlsx')
    const book = XLSX.utils.book_new()
    XLSX.utils.book_append_sheet(book, XLSX.utils.aoa_to_sheet([['첫 장'], ['제외']]), '대기')
    XLSX.utils.book_append_sheet(
      book,
      XLSX.utils.aoa_to_sheet([
        ['코드', '수량'],
        ['00123', 120],
      ]),
      '발주',
    )
    const buffer = Buffer.from(XLSX.write(book, { bookType: 'xlsx', type: 'array', bookSST: true }))
    const room = await postJson<ConversationRow>(
      api,
      API_BASE + '/api/agents/' + setup.agentId + '/conversations',
      setup.csrfHeaders,
      { title: '시트 선택 검사' },
    )
    await page.goto('/agents/' + setup.agentId + '/conversations/' + room.id)
    const [chooser] = await Promise.all([
      page.waitForEvent('filechooser'),
      page.getByRole('button', { name: '파일 첨부' }).click(),
    ])
    const name = '주문 자료.xlsx'
    await chooser.setFiles({
      name,
      mimeType: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
      buffer,
    })
    await expect(page.getByText(name, { exact: true }).first()).toBeVisible()
    const [uploaded, run] = await Promise.all([
      page.waitForResponse(
        (r) => r.request().method() === 'POST' && new URL(r.url()).pathname === '/api/uploads',
      ),
      waitForAcceptedRunStart(page, room.id, () =>
        sendMessage(page, '이 파일의 시트 이름을 알려 주세요.'),
      ),
    ])
    expect(uploaded.status()).toBe(201)
    const attachment = await uploaded.json()
    expect(attachment.id).toBeTruthy()
    await waitForRunStatus(api, room.id, run, 'completed')
    await page
      .locator('[data-moldy-message-role="user"]')
      .filter({ hasText: '이 파일의 시트 이름을 알려 주세요.' })
      .getByRole('button', { name: name + ' 파일 열기', exact: true })
      .click({ timeout: 15000 })
    const original = page.getByRole('dialog', { name, exact: true })
    await openDocumentTools(original)
    await original.getByRole('button', { name: '변환 · CSV' }).click({ timeout: 10000 })
    const dialog = page.getByRole('dialog').last()
    const publish = dialog.getByRole('button', { name: '변환본 만들기' })
    await expect(publish).toBeDisabled()
    await dialog.getByRole('button', { name: '발주', exact: true }).click({ timeout: 10000 })
    const [response] = await Promise.all([
      page.waitForResponse(
        (r) => r.url().endsWith('/api/documents/convert') && r.request().method() === 'POST',
      ),
      publish.click(),
    ])
    expect(response.request().postDataJSON().source_id).toBe(attachment.id)
    expect(response.request().postDataJSON().sheet_name).toBe('발주')
    expect(response.status(), await response.text()).toBe(201)
    const result = await response.json()
    const saved = await api.get(API_BASE + '/api/artifacts/' + result.artifact_id + '/download')
    expect((await saved.body()).toString()).toBe('\ufeff코드,수량\r\n00123,120\r\n')
    expect(
      await (
        await api.get(API_BASE + '/api/uploads/' + response.request().postDataJSON().source_id)
      ).body(),
    ).toEqual(buffer)
  })

  test('opens the same originals through messages, files and references without creating copies', async ({
    page,
  }) => {
    test.setTimeout(180000)
    page.setDefaultTimeout(12000)
    const config = test.info().config.metadata
    const base = randomUUID().replaceAll('-', '').slice(0, 10)
    const samples: { kind: string; mimeType: string; buffer: Buffer }[] = [
      { kind: 'md', mimeType: 'text/markdown', buffer: Buffer.from('# 봄 일정') },
      { kind: 'html', mimeType: 'text/html', buffer: Buffer.from('<h1>봄 일정</h1>') },
    ]
    const make = async (path: string, input: Record<string, unknown>) => {
      const response = await api.post(API_BASE + '/api/documents/' + path, {
        headers: setup.csrfHeaders,
        data: { request_id: randomUUID(), target_conversation_id: setup.conversationId, ...input },
      })
      expect(response.status(), await response.text()).toBe(201)
      const result = await response.json()
      const file = await api.get(API_BASE + '/api/artifacts/' + result.artifact_id + '/download')
      expect(file.status()).toBe(200)
      return { result, buffer: await file.body() }
    }
    if (config.requireEngines) {
      const office = 'application/vnd.openxmlformats-officedocument.'
      for (const [kind, mime, body] of [
        [
          'docx',
          'wordprocessingml.document',
          {
            paragraphs: ['봄 일정'],
            table: {
              headers: ['코드', '담당', '확인일'],
              rows: [
                ['00123', '김하늘', ''],
                ['00124', '', '12월 21일'],
              ],
            },
          },
        ],
        [
          'xlsx',
          'spreadsheetml.sheet',
          {
            sheet: '접수',
            rows: [
              ['행사', '수량'],
              ['봄 일정', 36],
            ],
          },
        ],
        [
          'pptx',
          'presentationml.presentation',
          { slides: [{ title: '봄 일정', lines: ['4월 3일'] }] },
        ],
      ] as const) {
        const { buffer } = await make('generate-office', {
          title: base,
          document: { kind, ...body },
        })
        samples.push({ kind, mimeType: office + mime, buffer })
      }
      const { result, buffer } = await make('generate-hwpx', {
        title: base,
        paragraphs: ['봄 일정'],
      })
      samples.push({ kind: 'hwpx', mimeType: 'application/x-hwpx', buffer })
      for (const kind of config.hangulPdf ? ['hwp', 'pdf'] : ['hwp']) {
        const converted = await make('convert', {
          source: 'artifact',
          source_id: result.artifact_id,
          source_version_id: result.version_id,
          source_sha256: createHash('sha256').update(buffer).digest('hex'),
          target_format: kind,
          accept_layout_changes: true,
        })
        samples.push({
          kind,
          mimeType: kind === 'pdf' ? 'application/pdf' : 'application/x-hwp',
          buffer: converted.buffer,
        })
      }
    }
    const room = await postJson<{ id: string }>(
      api,
      API_BASE + '/api/agents/' + setup.agentId + '/conversations',
      setup.csrfHeaders,
      { title: '첨부 열람 검사' },
    )
    const url = '/agents/' + setup.agentId + '/conversations/' + room.id
    const originals = samples.map((sample) => ({
      ...sample,
      name: base + sample.kind + '.' + sample.kind,
    }))
    await page.goto(url)
    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
    for (let i = 0; i < originals.length; i += 4) {
      const batch = originals.slice(i, i + 4)
      const [chooser] = await Promise.all([
        page.waitForEvent('filechooser'),
        page.getByRole('button', { name: '파일 첨부' }).click(),
      ])
      await chooser.setFiles(
        batch.map(({ name, mimeType, buffer }) => ({ name, mimeType, buffer })),
      )
      for (const { name } of batch)
        await expect(page.getByText(name, { exact: true }).first()).toBeVisible()
      const id = await waitForAcceptedRunStart(page, room.id, () =>
        sendMessage(page, '첨부한 파일의 이름을 알려 주세요.'),
      )
      await waitForRunStatus(api, room.id, id, 'completed')
    }
    await page.reload()
    await expect(composer).toBeEnabled()
    let pdfResponse: Response | undefined
    page.on('response', (response) => {
      if (response.ok() && response.headers()['content-type'] === 'application/pdf') {
        pdfResponse = response
      }
    })
    const verifyBody = async (dialog: Locator, { kind, name }: (typeof originals)[number]) => {
      await expect(dialog).toHaveCount(1)
      await expect(dialog.getByText(/\bv0\b|GenOffice|rhwp/i)).toHaveCount(0)
      if (kind === 'docx') {
        await expect(wordText(dialog, '봄 일정')).toBeVisible({ timeout: 20000 })
        await expect(wordText(dialog, '00123')).toBeVisible()
        await expect(wordText(dialog, '12월 21일')).toBeVisible()
        await page.setViewportSize({ width: 390, height: 850 })
        const actual = dialog.getByRole('button', { name: '원래 크기', exact: true })
        await actual.click()
        await dialog.getByRole('button', { name: '너비에 맞추기' }).click()
        await expect(actual).toBeVisible()
        await expect(wordText(dialog, '봄 일정')).toBeVisible()
        await page.setViewportSize({ width: 1440, height: 850 })
      } else if (kind === 'html')
        await expect(dialog.frameLocator('iframe').getByText('봄 일정')).toBeVisible()
      else if (kind === 'pdf') {
        await expect(dialog.getByTestId('pdf-page')).toBeVisible({ timeout: 15000 })
        const response = pdfResponse
        pdfResponse = undefined
        if (!response) throw Error('Missing PDF response for ' + name)
        expect(response.headers()['content-type']).toBe('application/pdf')
        expect((await response.body()).toString('ascii', 0, 5)).toBe('%PDF-')
        await expect
          .poll(() => visibleCanvasPixelCount(dialog.getByTestId('pdf-page')))
          .toBeGreaterThan(100)
      } else if (kind === 'pptx')
        await expect
          .poll(() => visibleCanvasPixelCount(dialog.getByTestId('pptx-preview-canvas')))
          .toBeGreaterThan(100)
      else if (kind.startsWith('hwp'))
        await expect(dialog.getByRole('img', { name })).toBeVisible({ timeout: 20000 })
      else await expect(dialog.getByText('봄 일정').first()).toBeVisible()
      expect(await dialog.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1)
    }
    const verify = async (sample: (typeof originals)[number]) => {
      const dialog = page.getByRole('dialog', { name: sample.name, exact: true })
      await verifyBody(dialog, sample)
      await page.keyboard.press('Escape')
      await expect(dialog).not.toBeVisible()
    }
    const message = page.locator('[data-moldy-message-role="user"]')
    for (const sample of originals) {
      await message.getByRole('button', { name: sample.name + ' 파일 열기' }).click()
      await verify(sample)
    }
    await page.getByRole('button', { name: '파일 패널', exact: true }).click()
    const rail = page.locator('[data-slot="chat-right-rail"]')
    for (const sample of originals) {
      await rail.getByRole('button', { name: sample.name + ' 파일 열기' }).click()
      await verify(sample)
    }
    const review = await postJson<{ id: string }>(
      api,
      API_BASE + '/api/agents/' + setup.agentId + '/conversations',
      setup.csrfHeaders,
      { title: '첨부 참조 검사' },
    )
    const flags = await getJson<{ read_v2: boolean }>(api, API_BASE + '/api/documents/capabilities')
    expect(flags.read_v2).toBe(config.documentReadV2)
    const searches: string[] = []
    const track = (request: { url(): string }) => {
      const url = new URL(request.url())
      if (url.pathname === '/api/documents/attachments')
        searches.push(url.searchParams.get('q') ?? '')
    }
    page.on('request', track)
    for (const sample of originals) {
      const [working] = await Promise.all([
        page.waitForResponse(
          (response) =>
            response.request().method() === 'GET' &&
            new URL(response.url()).pathname.endsWith(
              '/conversations/' + review.id + '/working-document',
            ),
        ),
        page.goto('/agents/' + setup.agentId + '/conversations/' + review.id),
      ])
      expect(working.status()).toBe(200)
      expect(new URL(working.url()).searchParams.get('cv')).toBe('2')
      expect(working.headers()['cache-control']).toBe('private, no-store')
      await expect(composer).toBeEnabled()
      await expect(composer).toHaveValue('')
      await composer.click()
      const query = '@' + base + sample.kind
      await composer.pressSequentially(query)
      await expect(composer).toHaveValue(query)
      if (!flags.read_v2) {
        await expect(page.getByText(sample.name, { exact: true })).toHaveCount(0)
        await expect(page.getByRole('button', { name: '문서 열기 · ' + sample.name })).toHaveCount(
          0,
        )
        await composer.press('Escape')
        continue
      }
      await expect.poll(() => searches).toContain(base + sample.kind)
      await page.getByText(sample.name, { exact: true }).first().click()
      await page.getByRole('button', { name: '문서 열기 · ' + sample.name, exact: true }).click()
      await verify(sample)
    }
    page.off('request', track)
    if (!flags.read_v2) expect(searches).toEqual([])
    for (const id of [room.id, review.id]) {
      expect(await getJson(api, API_BASE + '/api/conversations/' + id + '/artifacts')).toEqual([])
    }
    const attached = await getJson<{ id: string; name: string }[]>(
      api,
      API_BASE + '/api/conversations/' + room.id + '/files',
    )
    const names: typeof originals = []
    for (const sample of originals) {
      if (sample.kind === 'md' || sample.kind === 'html') {
        const file = attached.find((f) => f.name === sample.name)
        if (!file) throw Error('Missing original')
        await postJson(api, API_BASE + '/api/documents/working-copies', setup.csrfHeaders, {
          source_attachment_id: file.id,
          expected_sha256: createHash('sha256').update(sample.buffer).digest('hex'),
          request_id: randomUUID(),
          target_conversation_id: room.id,
          intent: 'resume',
        })
        names.push(sample)
      } else names.push({ ...sample, name: base + '.' + sample.kind })
    }
    await page.goto('/artifacts')
    const show = async (sample: (typeof names)[number]) => {
      const title = page.getByRole('heading', { name: sample.name, exact: true })
      const target = page
        .getByRole('button')
        .filter({ has: page.getByText(sample.name, { exact: true }) })
        .last()
      await expect(target).toBeVisible({ timeout: 20000 })
      await target.click()
      await expect(title).toBeVisible()
      const panel = page.locator('section').filter({ has: title }).last()
      return panel
    }
    for (const sample of names) {
      const panel = await show(sample)
      await verifyBody(panel, sample)
      await checkPreviewZoom(panel)
      const smaller = panel.getByRole('button', { name: '축소', exact: true })
      await smaller.focus()
      await page.keyboard.press('Tab')
      await expect(panel.getByRole('button', { name: '확대', exact: true })).toBeFocused()
      await panel
        .locator('[data-slot="document-body"]')
        .click({ button: 'right', position: { x: 3, y: 3 } })
      await expect(page.getByRole('menu')).toHaveCount(0)
      await expect(panel.getByText(/genoffice|rhwp/i)).toHaveCount(0)
    }
    const viewport = page.viewportSize()
    if (!viewport) throw Error('Expected viewport')
    const recent = page.getByRole('heading', { name: '최근 파일', exact: true })
    const preview = page
      .locator('section')
      .filter({
        has: page.getByRole('heading', { name: names[names.length - 1].name, exact: true }),
      })
      .last()
    for (const size of [{ width: 390, height: 844 }, { width: 1440, height: 800 }, viewport]) {
      await page.setViewportSize(size)
      await expect(recent).toBeVisible()
      await expect
        .poll(async () => {
          const a = await preview.boundingBox()
          const b = await recent.boundingBox()
          return Boolean(a && b && a.y + a.height <= b.y)
        })
        .toBe(true)
    }
    const contents = /\/api\/(?:conversations\/[^/]+\/)?artifacts\/[^/]+\/content(?:\?.*)?$/
    await page.route(contents, (route) =>
      route.request().method() === 'GET'
        ? route.fulfill({ status: 404, json: { detail: 'GenOffice rhwp internal' } })
        : route.continue(),
    )
    await page.reload()
    for (const sample of names) {
      const panel = await show(sample)
      await expect(panel.getByRole('alert').first()).toBeVisible({ timeout: 15000 })
      await expect(panel.getByText(/genoffice|rhwp|봄 일정/i)).toHaveCount(0)
      await expect(panel.locator('[data-slot="document-body"]')).toHaveCount(0)
    }
    await page.unroute(contents)
    await page.reload()
    for (const sample of names) {
      await verifyBody(await show(sample), sample)
    }
    expect(
      (await getJson<ArtifactRow[]>(api, API_BASE + '/api/conversations/' + room.id + '/artifacts'))
        .map((row) => row.display_name)
        .sort(),
    ).toEqual(
      originals
        .slice(0, 2)
        .map((x) => x.name)
        .sort(),
    )
  })

  test('limits access to uploaded Hangul pages when text extraction fails @document-engines', async ({
    page,
  }) => {
    const name = '추출 권한 확인.hwpx'
    const generated = await api.post(API_BASE + '/api/documents/generate-hwpx', {
      headers: setup.csrfHeaders,
      data: {
        request_id: randomUUID(),
        target_conversation_id: setup.conversationId,
        title: '추출 권한 확인',
        paragraphs: ['담당자 김하늘'],
      },
    })
    expect(generated.status(), await generated.text()).toBe(201)
    const original = await api.get(
      API_BASE + '/api/artifacts/' + (await generated.json()).artifact_id + '/download',
    )
    expect(original.status()).toBe(200)
    await page.goto(`/agents/${setup.agentId}/conversations/${setup.conversationId}`)
    await expect(page.getByText('Document Artifact Viewer E2E').first()).toBeVisible()
    const [chooser] = await Promise.all([
      page.waitForEvent('filechooser'),
      page.getByRole('button', { name: '파일 첨부' }).click(),
    ])
    await chooser.setFiles({ name, mimeType: 'application/x-hwpx', buffer: await original.body() })
    await expect(page.getByText(name).first()).toBeVisible()
    await waitForAcceptedRunStart(page, setup.conversationId, () =>
      sendMessage(page, '이 첨부 문서 제목을 알려 주세요.'),
    )
    const message = page.locator('[data-moldy-message-role="user"]').last()
    await message.getByRole('button', { name: name + ' 파일 열기' }).click({ timeout: 25000 })
    const dialog = page.getByRole('dialog', { name })
    const layout = dialog.getByRole('img', { name })
    const toggle = dialog.getByRole('button', { name: '추출한 글 보기' })
    await expect(layout).toBeVisible({ timeout: 20000 })
    const endpoint = /\/api\/uploads\/[^/]+\/content\?cv=2$/
    let status = 503
    await page.route(endpoint, (route) =>
      route.fulfill({ status, json: { detail: 'unavailable' } }),
    )
    await toggle.click()
    await expect(dialog.getByRole('alert')).toBeVisible()
    const restore = dialog.getByRole('button', { name: '문서 보기' })
    await restore.click()
    await expect(layout).toBeVisible()
    status = 404
    await toggle.click()
    await expect(dialog.getByRole('alert')).toBeVisible()
    await expect(restore).toHaveCount(0)
    await expect(layout).toHaveCount(0)
    await page.unroute(endpoint)
  })

  async function copyRotatedPdf() {
    const name = 'quarterly-review.pdf'
    const stream = 'BT /F1 18 Tf 50 90 Td (Review date) Tj ET'
    const objects = [
      '<</Type/Catalog/Pages 2 0 R>>',
      '<</Type/Pages/Kids[3 0 R]/Count 1>>',
      '<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 220]/Rotate 90/Resources<</Font<</F1 4 0 R>>>>/Contents 5 0 R>>',
      '<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>',
      `<</Length ${stream.length}>>\nstream\n${stream}\nendstream`,
    ]
    let text = '%PDF-1.4\n'
    let xref = 'xref\n0 6\n0000000000 65535 f \n'
    objects.forEach((o, i) => {
      xref += String(text.length).padStart(10, '0') + ' 00000 n \n'
      text += `${i + 1} 0 obj\n${o}\nendobj\n`
    })
    const buffer = Buffer.from(
      text + xref + 'trailer\n<</Size 6/Root 1 0 R>>\nstartxref\n' + text.length + '\n%%EOF\n',
    )
    const response = await api.post(API_BASE + '/api/uploads', {
      headers: setup.csrfHeaders,
      multipart: { file: { name, mimeType: 'application/pdf', buffer } },
    })
    expect(response.status()).toBe(201)
    const id = (await response.json()).id
    const copy = await api.post(API_BASE + '/api/documents/working-copies', {
      headers: setup.csrfHeaders,
      data: {
        source_attachment_id: id,
        expected_sha256: createHash('sha256').update(buffer).digest('hex'),
        target_conversation_id: setup.conversationId,
        request_id: randomUUID(),
        intent: 'resume',
      },
    })
    return { name, buffer, id, copy }
  }

  test('highlights one line in a rotated PDF copy and preserves uploaded bytes @document-engines', async ({
    page,
  }) => {
    const flags = await getJson<{ editors?: Record<string, unknown> }>(
      api,
      API_BASE + '/api/documents/capabilities',
    )
    expect(flags.editors?.pdf).toBeTruthy()
    const { name, buffer, id, copy } = await copyRotatedPdf()
    expect(copy.status(), await copy.text()).toBe(201)
    const { artifact_id } = await copy.json()
    await page.goto(`/agents/${setup.agentId}/conversations/${setup.conversationId}`)
    await expect(page.getByText('Document Artifact Viewer E2E').first()).toBeVisible()
    await openArtifactViewer(page, name)
    const panel = artifactViewerPanel(page, name)
    await checkPreviewZoom(panel)
    await openDocumentTools(panel)
    await panel.getByRole('button', { name: '항목 편집' }).click()
    const modal = page.getByRole('dialog').last()
    await modal.getByRole('checkbox', { name: /Review date/ }).check()
    await modal.getByRole('button', { name: '변경 검토' }).click()
    await expect(modal.getByText('강조 표시')).toBeVisible()
    await modal.getByRole('button', { name: '저장 확정' }).click()
    await expect(modal).not.toBeVisible()
    const after = await (
      await api.get(API_BASE + '/api/artifacts/' + artifact_id + '/download')
    ).body()
    expect(after.subarray(0, buffer.length)).toEqual(buffer)
    expect(after.toString('latin1')).toContain('/Highlight')
    expect(await (await api.get(API_BASE + '/api/uploads/' + id)).body()).toEqual(buffer)
    await openDocumentTools(panel)
    await panel.getByRole('button', { name: '변환 · MD' }).click()
    const sheet = page.getByRole('dialog').last()
    const matcher = '**/api/documents/convert'
    let canceledId = ''
    let release!: () => void
    const rejection = page.waitForResponse(
      (r) => r.url().endsWith('/api/documents/convert') && r.request().method() === 'POST',
    )
    const gate = new Promise<void>((done) => {
      release = done
    })
    const sent = page.waitForRequest(
      (r) => r.url().endsWith('/api/documents/convert') && r.method() === 'POST',
    )
    await page.route(matcher, async (route) => {
      if (route.request().method() !== 'POST') return route.continue()
      await gate
      await route.continue()
    })
    try {
      await sheet.getByRole('button', { name: '변환본 만들기' }).click()
      canceledId = (await sent).postDataJSON().request_id
      await sheet.getByRole('button', { name: '변환 중단' }).click()
      await expect(sheet.getByText('변환을 중단했어요. 새 파일을 만들지 않았어요.')).toBeVisible()
    } finally {
      release()
    }
    const rejected = await rejection
    expect(rejected.status()).toBe(409)
    expect(await rejected.text()).toContain('CONVERSION_CANCELED')
    await page.unroute(matcher)
    const [converted] = await Promise.all([
      page.waitForResponse(
        (r) => r.url().endsWith('/api/documents/convert') && r.request().method() === 'POST',
      ),
      sheet.getByRole('button', { name: '변환본 만들기' }).click(),
    ])
    expect(converted.request().postDataJSON().request_id).not.toBe(canceledId)
    expect(converted.status(), await converted.text()).toBe(201)
    const output = await converted.json()
    expect(output.version_number).toBe(1)
    expect(output.artifact_id).not.toBe(artifact_id)
    const file = await api.get(API_BASE + '/api/artifacts/' + output.artifact_id + '/download')
    expect(await file.text()).toBe('    Review date\n')
    await expect(sheet.getByText('quarterly-review.md').first()).toBeVisible()
    await expect(sheet.getByRole('button', { name: '변환본 열기', exact: true })).toBeVisible()
    await sheet.getByRole('button', { name: '닫기', exact: true }).last().click()
    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
    await expect(composer).toBeVisible({ timeout: UI_TIMEOUT_MS })
    await expect(composer).toBeEnabled({ timeout: UI_TIMEOUT_MS })
    await openDocumentTools(panel)
    await panel.getByRole('button', { name: '이 문서로 대화' }).click()
    await expect(page.getByText('작업 문서 · quarterly-review.pdf v2')).toBeVisible()
    await waitForAcceptedRunStart(page, setup.conversationId, () =>
      sendMessage(page, 'E2E_WORKING_PDF 작업 중인 PDF를 Markdown으로 변환해 주세요.'),
    )
    const review = page.getByRole('button', { name: '변환 검토' })
    await expect(review).toBeVisible({ timeout: 25000 })
    await review.click()
    const confirmation = page.getByRole('dialog').last()
    await expect(confirmation.getByText('Review date')).toBeVisible()
    const [accepted] = await Promise.all([
      page.waitForResponse((r) => r.url().endsWith('/commit') && r.request().method() === 'POST'),
      confirmation.getByRole('button', { name: '변환본 만들기' }).click(),
    ])
    expect(accepted.status()).toBe(201)
    const agentResult = await accepted.json()
    expect(agentResult.artifact_id).not.toBe(artifact_id)
    expect(
      await (
        await api.get(API_BASE + '/api/artifacts/' + agentResult.artifact_id + '/download')
      ).text(),
    ).toBe('    Review date\n')
    await expect(review).not.toBeVisible()
    await expect(page.getByText('작업 문서 · quarterly-review.pdf v2')).toBeVisible()
    expect(
      await (await api.get(API_BASE + '/api/artifacts/' + artifact_id + '/download')).body(),
    ).toEqual(after)
    const convertedName = 'quarterly-review.md'
    const openCopy = page.getByRole('button', { name: '변환본 열기', exact: true })
    const downloadCopy = page.getByRole('link', { name: '변환본 다운로드' })
    await expect(downloadCopy).toHaveAttribute(
      'href',
      new RegExp(
        '/' + agentResult.artifact_id + '/download\\?version_id=' + agentResult.version_id,
      ),
    )
    await openCopy.click()
    await expect(page.getByText('작업 문서 · quarterly-review.md v1')).toBeVisible()
    const convertedPanel = artifactViewerPanel(page, convertedName)
    await expect(convertedPanel.getByText('Review date', { exact: true })).toBeVisible()
    await page.getByRole('button', { name: '변환 전 문서 열기' }).click()
    await expect(panel.getByTestId('pdf-page')).toBeVisible({ timeout: 15000 })
    const words = panel.getByTestId('pdf-text').getByText('Review date', { exact: true })
    await expect(words).toBeVisible()
    expect(
      await words.evaluate((element) => {
        const range = document.createRange()
        range.selectNodeContents(element)
        const selection = window.getSelection()
        selection?.removeAllRanges()
        selection?.addRange(range)
        return selection?.toString()
      }),
    ).toBe('Review date')
    await expect(page.getByText('작업 문서 · quarterly-review.md v1')).toBeVisible()
    await openCopy.click()
    const edit = convertedPanel.getByRole('button', { name: '원문 편집', exact: true })
    const editor = page.getByRole('dialog', { name: convertedName })
    const input = editor.frameLocator('iframe').getByRole('textbox')
    const contextUrl = API_BASE + '/api/conversations/' + setup.conversationId + '/working-document'
    const working = await getJson<{
      document: { id: string; version_id: string; edit_target_id: string | null }
    }>(api, contextUrl)
    expect(working.document).toMatchObject({
      id: agentResult.artifact_id,
      version_id: agentResult.version_id,
      edit_target_id: null,
    })
    const ask = await waitForAcceptedRunStart(page, setup.conversationId, () =>
      sendMessage(page, 'E2E_CONVERTED_QUESTION 변환본의 첫 줄을 읽어 주세요.'),
    )
    await waitForRunStatus(api, setup.conversationId, ask, 'completed')
    await expect(
      page.getByText('변환본의 첫 줄은 Review date입니다.', { exact: true }).last(),
    ).toBeVisible()
    await edit.click()
    await expect(input).toContainText('Review date')
    await input.click()
    await input.press('ControlOrMeta+a')
    await page.keyboard.insertText('Review date revised')
    await editor.getByRole('button', { name: '변경 검토' }).click()
    await editor.getByRole('button', { name: '저장 확정' }).click()
    await expect(page.getByText('작업 문서 · quarterly-review.md v2')).toBeVisible()
    const followUp = await waitForAcceptedRunStart(page, setup.conversationId, () =>
      sendMessage(page, 'E2E_REVISED_QUESTION 수정된 첫 줄을 읽어 주세요.'),
    )
    await waitForRunStatus(api, setup.conversationId, followUp, 'completed')
    await expect(
      page.getByText('저장된 첫 줄은 Review date revised입니다.', { exact: true }).last(),
    ).toBeVisible()
    const saved = await api.get(
      API_BASE + '/api/artifacts/' + agentResult.artifact_id + '/download',
    )
    expect((await saved.text()).trim()).toBe('Review date revised')
    expect(
      await (await api.get(API_BASE + '/api/artifacts/' + output.artifact_id + '/download')).text(),
    ).toBe('    Review date\n')
    expect(
      await (await api.get(API_BASE + '/api/artifacts/' + artifact_id + '/download')).body(),
    ).toEqual(after)
  })

  test('links a local picture when making a new HTML copy from an uploaded message', async ({
    page,
  }) => {
    const filename = 'embedded-image.html'
    const html = '<p>그림 연결 검수</p><img src="assets/card.png" alt="보고서">'
    await page.goto(`/agents/${setup.agentId}/conversations/${setup.conversationId}`)
    await expect(page.getByText('Document Artifact Viewer E2E').first()).toBeVisible()
    const [chooser] = await Promise.all([
      page.waitForEvent('filechooser'),
      page.getByRole('button', { name: '파일 첨부' }).click(),
    ])
    await chooser.setFiles({ name: filename, mimeType: 'text/html', buffer: Buffer.from(html) })
    await expect(page.getByText(filename).first()).toBeVisible()
    await waitForAcceptedRunStart(page, setup.conversationId, () =>
      sendMessage(page, '첨부한 문서의 제목을 확인해 줘.'),
    )
    const message = page.locator('[data-moldy-message-role="user"]').last()
    await message.getByRole('button', { name: filename + ' 파일 열기' }).click({ timeout: 25000 })
    const dialog = page.getByRole('dialog', { name: filename })
    await dialog.getByRole('button', { name: '그림 연결' }).click()
    await dialog.locator('input[type=file]').setInputFiles({
      name: 'card.png',
      mimeType: 'image/png',
      buffer: Buffer.from(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC',
        'base64',
      ),
    })
    const path = dialog.getByRole('textbox', { name: 'card.png의 상대 경로' })
    await path.fill('../card.png')
    const create = dialog.getByRole('button', { name: '그림을 포함해 새 사본 만들기' })
    await expect(create).toBeDisabled()
    await path.fill('assets/card.png')
    const available = await fs
      .access('public/document-engines/' + editorPin.build + '/text.js')
      .then(
        () => true,
        () => false,
      )
    if (!available) {
      expect(test.info().config.metadata.requireEngines).toBeFalsy()
      await create.click()
      await expect(dialog.getByRole('alert')).toBeVisible()
      return
    }
    const [response] = await Promise.all([
      page.waitForResponse(
        (r) => r.url().endsWith('/api/documents/working-copies') && r.request().method() === 'POST',
      ),
      create.click(),
    ])
    expect(response.status(), await response.text()).toBe(201)
    const row = await response.json()
    await expect(
      page.getByRole('dialog').last().frameLocator('iframe').getByRole('textbox'),
    ).toContainText('assets/card.png')
    const assets = await getJson<Record<string, string>>(
      api,
      API_BASE + '/api/artifacts/' + row.artifact_id + '/versions/' + row.version_id + '/resources',
    )
    expect(assets['assets/card.png']).toMatch(/^data:image\/png;base64,/)
  })

  test('opens long HTML with approved assets and keeps document code isolated', async ({
    page,
  }) => {
    test.setTimeout(90000)
    const name = 'card-test.html'
    const denied: string[] = []
    page.on('request', (r) => {
      if (r.url().includes('document-test.invalid')) denied.push(r.url())
    })
    const image = Buffer.from(
      'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGNgYGAAAAAEAAH2FzhVAAAAAElFTkSuQmCC',
      'base64',
    )
    const html = `<!doctype html><button data-moldy-toggle="info">보기</button><section id="info" hidden>내부 카드</section>
     <script>document.body.textContent='script executed';window.open('https://document-test.invalid')</script>
     <img src="assets/card.png" alt="도표"><img src="https://document-test.invalid/pixel">
     <!--${'가'.repeat(360000)}--><p>전체 문서 마지막 줄</p>`
    async function upload(filename: string, mimeType: string, buffer: Buffer) {
      const result = await api.post(API_BASE + '/api/uploads', {
        headers: setup.csrfHeaders,
        multipart: { file: { name: filename, mimeType, buffer } },
      })
      expect(result.status()).toBe(201)
      return (await result.json()).id
    }
    const imageId = await upload('card.png', 'image/png', image)
    const fileId = await upload(name, 'text/html', Buffer.from(html))
    const response = await api.post(API_BASE + '/api/documents/working-copies', {
      headers: setup.csrfHeaders,
      data: {
        source_attachment_id: fileId,
        expected_sha256: createHash('sha256').update(html).digest('hex'),
        request_id: randomUUID(),
        intent: 'new',
        target_conversation_id: setup.conversationId,
        resources: [
          {
            path: 'assets/card.png',
            attachment_id: imageId,
            sha256: createHash('sha256').update(image).digest('hex'),
          },
        ],
      },
    })
    expect(response.status()).toBe(201)
    await page.goto(`/agents/${setup.agentId}/conversations/${setup.conversationId}`)
    await expect(page.getByText('Document Artifact Viewer E2E').first()).toBeVisible()
    await openArtifactViewer(page, name)
    const rail = artifactViewerPanel(page, name)
    await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], {
      origin: new URL(page.url()).origin,
    })
    await rail.getByRole('button', { name: '원문 복사' }).click()
    await expect
      .poll(() =>
        page.evaluate(() =>
          navigator.clipboard.readText().then((value) => [value.length, value.slice(-20)]),
        ),
      )
      .toEqual([html.length, html.slice(-20)])
    await expect(rail.getByRole('button', { name: '전체 보기' })).toBeVisible()
    await rail.getByRole('button', { name: '전체 보기' }).click()
    const body = rail.frameLocator('iframe')
    await expect(body.getByText('전체 문서 마지막 줄')).toBeVisible()
    await checkPreviewZoom(rail)
    expect(
      await body.getByAltText('도표').evaluate((node) => (node as HTMLImageElement).naturalWidth),
    ).toBe(1)
    await body.getByRole('button').click()
    await expect(body.getByText('내부 카드')).toBeHidden()
    await rail.getByRole('button', { name: '카드 펼치기 사용' }).click()
    await body.getByRole('button').click()
    await expect(body.getByText('내부 카드')).toBeVisible()
    await expect(body.getByText('script executed')).toHaveCount(0)
    expect(denied).toEqual([])
  })

  test('marks generated artifacts failed when the run is canceled before final answer', async ({
    page,
    errors,
  }) => {
    test.setTimeout(180_000)
    const cancelApi = await playwrightRequest.newContext({
      baseURL: API_BASE,
      storageState: { cookies: [], origins: [] },
    })
    let cancelSetup: E2ESetup | null = null

    try {
      cancelSetup = await setupDocumentAgent(cancelApi)
      await page.goto(`/agents/${cancelSetup.agentId}/conversations/${cancelSetup.conversationId}`)
      await page.waitForLoadState('domcontentloaded')
      await sendMessage(
        page,
        'E2E_DOCX E2E_ARTIFACT_SLOW_FINAL 문서를 생성한 뒤 최종 답변 중 취소할게.',
      )
      await approveExecuteInSkill(page, 'docx-document')

      const artifact = await waitForArtifactByName(
        cancelApi,
        cancelSetup.conversationId,
        'moldy-docx-demo.docx',
        SLOW_ARTIFACT_TIMEOUT_MS,
      )
      expect(artifact.status).toBe('ready')

      const cancelConversationId = cancelSetup.conversationId
      const activeRun = await waitForActiveRun(cancelApi, cancelConversationId)
      const cancelResponse = page.waitForResponse((response) => {
        if (response.request().method() !== 'POST') return false
        const url = response.url()
        return (
          url.includes(`/api/conversations/${cancelConversationId}/runs/${activeRun.id}/cancel`) ||
          url.includes(`/threads/${cancelConversationId}/runs/${activeRun.id}/cancel`)
        )
      })
      await page.locator('[data-moldy-stop-button="true"]').click()
      const cancelResult = await cancelResponse
      expect(cancelResult.ok()).toBeTruthy()
      await waitForRunStatus(cancelApi, cancelSetup.conversationId, activeRun.id, 'canceled')

      const finalizedArtifact = await waitForArtifactByName(
        cancelApi,
        cancelSetup.conversationId,
        'moldy-docx-demo.docx',
        SLOW_ARTIFACT_TIMEOUT_MS,
      )
      expect(finalizedArtifact.status).toBe('failed')
      await screenshot(page, captureDir, 'canceled-artifact-failed.png')

      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
    } finally {
      if (cancelSetup) {
        await deleteOk(
          cancelApi,
          `${API_BASE}/api/agents/${cancelSetup.agentId}`,
          cancelSetup.csrfHeaders,
        )
      }
      await cancelApi.dispose()
    }
  })
})
