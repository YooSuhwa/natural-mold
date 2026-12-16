import type { Locator, Page } from '@playwright/test'
import { expect } from '../fixtures'
import { agUiRunsRoute } from './ag-ui-stream-acceptance'
import { installAuthPause } from './ag-ui-auth-card'
import { checkVisibleControl, measureRegion } from './design-baseline'
import {
  created,
  requirement,
  resourceName,
  withAgent,
  type DesignContext,
} from './design-fixtures'

const composer = (page: Page) => page.locator('main textarea[data-moldy-composer-input="true"]')

async function inConversation(
  context: DesignContext,
  run: (id: string, open: () => Promise<void>) => Promise<void>,
) {
  await withAgent(context, async (agent, createConversation) => {
    const id = await createConversation()
    await run(id, async () => {
      await context.page.goto('/agents/' + agent + '/conversations/' + id)
      await expect(composer(context.page)).toBeVisible()
    })
  })
}

async function checkComposer(page: Page, card: Locator) {
  await page.setViewportSize({ width: 640, height: 450 })
  const input = composer(page)
  const send = page
    .locator('[data-moldy-thread-composer] [data-composer-actions]')
    .getByRole('button', {
      name: /^(전송|Send message|다음 요청으로 대기|Queue as next request)$/,
    })
  await checkVisibleControl(input, 'Composer at 200%')
  await checkVisibleControl(send, 'Send action at 200%')
  expect
    .soft(
      await card.evaluate((node) => {
        for (let parent = node.parentElement; parent; parent = parent.parentElement) {
          if (parent.querySelector('[data-moldy-composer-input]')) return false
          if (
            /^(auto|scroll)$/.test(getComputedStyle(parent).overflowY) &&
            parent.clientHeight > 0 &&
            parent.scrollHeight > parent.clientHeight
          )
            return true
        }
        return false
      }),
      'Long connection notices scroll independently of the composer',
    )
    .toBe(true)
}

export async function checkStart(context: DesignContext) {
  const { page, locale } = context
  await inConversation(context, async (id, open) => {
    const first = requirement()
    const archive = requirement('Archive' + resourceName)
    const other = requirement('Temporary' + resourceName)
    await page.route(agUiRunsRoute(id), (route) =>
      route.fulfill({
        status: 409,
        json: {
          error: {
            code: 'credential_binding_required',
            message: 'Connect first',
            details: {
              connection: {
                requirements: [
                  first,
                  { ...archive, resource: { ...archive.resource, id: 'archive' } },
                  {
                    ...other,
                    reason: 'transient',
                    resource: { ...other.resource, id: 'temporary' },
                    connect: { ...other.connect, kind: 'none' },
                  },
                ],
              },
            },
          },
        },
      }),
    )
    await open()
    await composer(page).fill('Find the latest report')
    await composer(page).press('Enter')
    const card = page
      .getByRole('region')
      .filter({ has: page.getByRole('button', { name: resourceName }) })
    await expect(
      card.getByRole('button', { name: locale === 'ko' ? '다시 시도' : 'Try again' }),
    ).toBeVisible()
    await expect(card.getByRole('listitem')).toHaveCount(3)
    await measureRegion(page, card, 'Start refusal and retry actions')
    await checkComposer(page, card)
  })
}

const waitId = '00000000-0000-4000-8000-000000000051'
const endedId = '00000000-0000-4000-8000-000000000052'
const inputId = '00000000-0000-4000-8000-000000000053'

async function overlayHistory(page: Page, id: string, fields: Record<string, unknown>) {
  const base = '**/api/conversations/' + id
  for (const endpoint of ['snapshot', 'history-page']) {
    await page.route(base + '/ag-ui/' + endpoint + '**', async (route) => {
      const response = await route.fetch()
      expect(response.ok()).toBe(true)
      const json = await response.json()
      const history = endpoint === 'snapshot' ? json : json.history
      Object.assign(history, fields)
      await route.fulfill({ response, json })
    })
  }
}

async function installInput(page: Page, id: string, fields: Record<string, unknown>) {
  const base = '**/api/conversations/' + id
  await page.route(base + '/run-inputs', (route) =>
    route.fulfill({
      json: {
        queue_paused: false,
        items: [
          {
            id: inputId,
            conversation_id: id,
            run_id: null,
            client_request_id: 'request',
            source: 'chat',
            status: 'pending',
            priority: 0,
            position: 1,
            revision: 1,
            input_payload: { messages: [{ role: 'user', content: 'Report' }] },
            attachment_ids: [],
            resource_context: [],
            checkpoint_id: null,
            claimed_at: null,
            created_at: created,
            updated_at: created,
            ...fields,
          },
        ],
      },
    }),
  )
}

async function installWaits(page: Page, id: string, draftReady: Promise<void>) {
  const base = '**/api/conversations/' + id
  const requirements = [requirement()]
  const waiting = {
    waitId,
    inputId,
    targetKind: 'input',
    status: 'waiting',
    lastOutcome: null,
    continuation: null,
    sourceRunId: null,
    continuationRunId: null,
    requirements,
  }
  const connectionWaits = [
    waiting,
    { ...waiting, waitId: endedId, status: 'canceled', inputId: 'previous' },
  ]
  await overlayHistory(page, id, { connectionWaits })
  await installInput(page, id, { connection_wait: { wait_id: waitId, status: 'waiting' } })
  await page.route(base + '/tool-connection-waits/*', async (route) => {
    const ended = route
      .request()
      .url()
      .endsWith('/' + endedId)
    if (ended) await draftReady
    await route.fulfill({
      json: {
        wait_id: ended ? endedId : waitId,
        target_kind: 'input',
        status: ended ? 'canceled' : 'waiting',
        requirements,
        last_outcome: null,
        continuation: null,
        continuation_run_id: null,
        expires_at: '2030-12-01T00:00:00Z',
        input_text: ended ? resourceName.repeat(5) : null,
      },
    })
  })
}

export async function checkWaits(context: DesignContext) {
  const { page, locale } = context
  await inConversation(context, async (id, open) => {
    const draft = Promise.withResolvers<void>()
    await installWaits(page, id, draft.promise)
    try {
      await open()
      await composer(page).fill('Draft')
    } finally {
      draft.resolve()
    }
    const waiting = page.getByRole('region', { name: new RegExp(resourceName) })
    const ended = page.getByRole('region', {
      name: locale === 'ko' ? '이 요청을 취소했어요' : 'Request canceled',
    })
    await expect(waiting.getByRole('heading')).toContainText(resourceName)
    await expect(
      waiting.getByRole('button', { name: locale === 'ko' ? '다시 확인' : 'Check again' }),
    ).toBeVisible()
    await expect(
      ended.getByRole('button', { name: locale === 'ko' ? '보낸 글 복사' : 'Copy message' }),
    ).toBeVisible()
    const queue = page.locator('[data-moldy-message-queue]')
    const status = queue.locator('[data-moldy-queue-connection-wait]')
    await expect(status).toHaveText(locale === 'ko' ? '연결 기다리는 중' : 'Waiting for connection')
    await measureRegion(page, waiting, 'Waiting card')
    await measureRegion(page, ended, 'Ended wait and restored text')
    await measureRegion(page, queue, 'Waiting queue', {
      reviewed: {
        reason:
          'e2272a76c queue menu is 28x28 outside pilot pages. Remove on touch-size migration.',
        expires: '2027-03-31',
        knownTouchTargets: [
          {
            selector: '[data-moldy-queue-item] button[data-slot="button"][aria-expanded="false"]',
            count: 1,
            height: 28,
            width: 28,
          },
        ],
      },
    })
    await checkComposer(page, waiting)
    await expect
      .soft(status.locator('[data-status="needs_connection"] svg'), 'Waiting status icon')
      .toBeVisible({ timeout: 1000 })
    const close = ended.locator('button[aria-label]')
    const label = locale === 'ko' ? '연결 안내 닫기' : 'Close connection notice'
    await expect.soft(close).toHaveAccessibleName(label, { timeout: 1000 })
    if (!(await page.evaluate(() => matchMedia('(pointer: coarse)').matches))) {
      await page.setViewportSize({ width: 1440, height: 900 })
      await close.hover()
      const tooltip = page.locator('[data-slot="tooltip-content"]')
      await expect.soft(tooltip).toBeVisible({ timeout: 2000 })
      await expect.soft(tooltip).toHaveText(label, { timeout: 2000 })
    }
  })
}

const failedRun = '00000000-0000-4000-8000-000000000054'

export async function checkNonResumable(context: DesignContext) {
  const { page, locale } = context
  await inConversation(context, async (id, open) => {
    await installInput(page, id, { run_id: failedRun, source: 'steer', status: 'claimed' })
    await overlayHistory(page, id, {
      runId: failedRun,
      runStatus: 'failed',
      errorCode: 'run_failed',
      failedPhysicalRunId: failedRun,
      latestPhysicalRunId: failedRun,
      selectedPhysicalRunId: failedRun,
      connection: { requirements: [{ ...requirement(), phase: 'launch' }] },
    })
    await open()
    const card = page.getByRole('region', { name: new RegExp(resourceName) })
    await expect(
      card.getByText(locale === 'ko' ? /다시 요청해 주세요/ : /send your request again/),
    ).toBeVisible()
    await expect(card.getByRole('button', { name: resourceName })).toBeVisible()
    await measureRegion(page, card, 'Non-resumable chat connection')
  })
}

export async function checkSkipped(context: DesignContext) {
  const { page, locale } = context
  await inConversation(context, async (id, open) => {
    const link = { physicalRunId: failedRun, checkpointId: 'checkpoint' }
    const transient = requirement('Temporary' + resourceName)
    await overlayHistory(page, id, {
      checkpointId: link.checkpointId,
      activeTipMessageId: 'answer',
      latestPhysicalRunId: failedRun,
      messages: [
        { id: 'question', role: 'user', content: 'Find reports' },
        { id: 'answer', role: 'assistant', content: 'Summary' },
      ],
      messageLinks: [
        { ...link, messageId: 'question', uiMessageId: 'question-ui' },
        {
          ...link,
          messageId: 'answer',
          uiMessageId: 'answer-ui',
          parentMessageId: 'question',
          connectionSkipped: [
            { ...requirement(), required: false },
            {
              ...transient,
              required: false,
              reason: 'transient',
              resource: { ...transient.resource, id: 'temporary' },
              connect: { ...transient.connect, kind: 'none' },
            },
          ],
        },
      ],
    })
    await open()
    const card = page.getByRole('region', {
      name: locale === 'ko' ? '일부 도구 없이 답했어요' : 'Answered without some tools',
    })
    await expect(card.getByRole('listitem')).toHaveCount(2)
    await expect(card.getByRole('button', { name: resourceName })).toBeVisible()
    await measureRegion(page, card, 'Skipped tools below the answer')
  })
}

function pending(id: string, names: string[]) {
  return {
    id,
    value: {
      type: 'auth_required',
      reason: 'auth_needed',
      attempt: 1,
      items: names.map((name, index) => {
        const req = requirement(name)
        return {
          resource_type: req.resource.type,
          resource_name: name,
          tool_names: req.tool_names,
          fixable_by: 'me',
          connect: { kind: 'binding' },
          connection: {
            ...req,
            phase: 'in_run',
            resource: { ...req.resource, id: id + '-' + index },
          },
        }
      }),
    },
  }
}

export async function checkInterrupted(context: DesignContext) {
  const { page, locale } = context
  await inConversation(context, async (id, open) => {
    await installAuthPause(page, id, pending('design-pending', [resourceName]))
    await open()
    const card = page.getByRole('region', { name: new RegExp(resourceName) })
    await expect(card.getByRole('heading')).toContainText(resourceName)
    await expect(
      card.getByRole('button', {
        name: locale === 'ko' ? '연결 없이 계속' : 'Continue without connecting',
      }),
    ).toBeVisible()
    await expect(
      card.getByRole('button', { name: locale === 'ko' ? '작업 취소' : 'Cancel task' }),
    ).toBeVisible()
    await measureRegion(page, card, 'Interrupted run and skip actions')
  })
}

export async function checkInterruptedList(context: DesignContext) {
  const { page, locale } = context
  await inConversation(context, async (id, open) => {
    const names = ['Alpha' + resourceName, 'Beta' + resourceName]
    await installAuthPause(page, id, pending('multiple', names))
    await open()
    const card = page.getByRole('region', {
      name: locale === 'ko' ? /도구가 2개/ : /2 tools need a connection/,
    })
    await expect(card.getByRole('listitem')).toHaveCount(2)
    for (const name of names) await expect(card.getByRole('button', { name })).toBeVisible()
    await measureRegion(page, card, 'Multiple interrupted connections')
  })
}
