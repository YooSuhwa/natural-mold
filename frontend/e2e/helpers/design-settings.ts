import { expect } from '../fixtures'
import { measureRegion } from './design-baseline'
import { created, resourceId, resourceName, withAgent, type DesignContext } from './design-fixtures'

export async function checkManifest(context: DesignContext) {
  const { page, locale } = context
  await withAgent(context, async (agent) => {
    const base = '**/api/agents/' + agent
    await page.route(base, async (route) => {
      const response = await route.fetch()
      expect(response.ok()).toBe(true)
      await route.fulfill({
        response,
        json: {
          ...(await response.json()),
          tool_manifest_prompt_active: true,
          system_prompt: '## Tool Guidelines',
        },
      })
    })
    const preview = page.getByTestId('tool-manifest-preview')
    const notice = page.getByTestId('tool-manifest-notice')
    const summary = preview.locator('summary')
    const checkWords = async (state: string) => {
      if (locale !== 'ko') return
      const unwrapped = await preview
        .locator('p')
        .or(notice)
        .evaluateAll((nodes) =>
          nodes
            .filter((node) => getComputedStyle(node).wordBreak !== 'keep-all')
            .map((node) => node.textContent),
        )
      expect.soft(unwrapped, state + ' Korean instructions').toEqual([])
    }
    let state: 'open' | 'failed' | 'empty' = 'open'
    const release = Promise.withResolvers<void>()
    await page.route(base + '/tool-manifest-preview', async (route) => {
      await release.promise
      if (state === 'failed')
        return route.fulfill({
          status: 503,
          json: { error: { code: 'unavailable', message: 'Try again' } },
        })
      await route.fulfill({ json: { prompt: state === 'open' ? resourceName : '' } })
    })
    const open = async () => {
      await page.setViewportSize({ width: 1440, height: 900 })
      await page.goto('/agents/' + agent + '/settings')
      await expect(notice).toBeVisible()
      await summary.click()
      await expect(preview).toHaveJSProperty('open', true)
    }
    try {
      await open()
      await expect(preview.getByRole('status')).toBeVisible()
      await checkWords('Loading')
    } finally {
      release.resolve()
    }
    await expect(page.getByTestId('tool-manifest-preview-prompt')).toHaveText(resourceName)
    await measureRegion(page, preview, 'Open tool preview')
    await checkWords('Open')
    state = 'failed'
    await open()
    await expect(
      preview.getByText(/도구 정보를 불러오지 못했어요|Couldn't load the tool information/),
    ).toBeVisible()
    await measureRegion(page, preview, 'Tool preview error')
    await checkWords('Error')
    state = 'empty'
    await open()
    await expect(
      preview.getByText(/지금 구성에서는 붙는 도구 정보가 없어요|No tool information is added/),
    ).toBeVisible()
    await measureRegion(page, preview, 'Empty tool preview')
    await checkWords('Empty')
  })
}

export async function checkSchedule({ page, locale }: DesignContext) {
  const trigger = {
    id: resourceId,
    agent_id: 'research',
    agent_name: 'Research',
    name: resourceName,
    input_message: 'Find reports',
    trigger_type: 'interval',
    schedule_config: { interval_minutes: 60 },
    timezone: 'UTC',
    status: 'paused',
    last_run_at: created,
    next_run_at: null,
    schedule_conversation_id: null,
    last_error: null,
  }
  await page.route('**/api/triggers', (route) => route.fulfill({ json: [trigger] }))
  await page.route('**/api/triggers/' + trigger.id + '/runs', (route) =>
    route.fulfill({
      json: [
        {
          id: 'run',
          agent_id: trigger.agent_id,
          trigger_id: trigger.id,
          started_at: created,
          status: 'failed',
          source: 'scheduled',
          duration_ms: null,
          reason_code: 'connection_unavailable',
        },
      ],
    }),
  )
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/settings/schedules')
  await page
    .getByRole('row')
    .filter({ hasText: resourceName })
    .getByRole('button', {
      name: locale === 'ko' ? '실행 이력' : 'Run history',
    })
    .click()
  const reason = page
    .getByRole('dialog')
    .locator('p')
    .filter({
      hasText: locale === 'ko' ? '잠시 뒤에 다시 실행해 주세요' : 'Run it again in a moment',
    })
  await measureRegion(page, reason, 'Schedule stop reason', {
    check: async (width) => {
      const layout = await reason.evaluate((node) => {
        const box = node.getBoundingClientRect()
        const icon = node.querySelector('svg')?.getBoundingClientRect()
        const text = getComputedStyle(node)
        const lineHeight = parseFloat(text.lineHeight)
        return {
          lines: box.height / lineHeight,
          wordBreak: text.wordBreak,
          iconWidth: icon?.width ?? 0,
          iconOnFirstLine: !!icon && icon.top + icon.height / 2 < box.top + lineHeight,
        }
      })
      if (locale === 'ko') expect.soft(layout.wordBreak).toBe('keep-all')
      if (width === 320) {
        expect.soft(layout.lines, 'Entire follow-up sentence wraps').toBeGreaterThan(1)
        expect.soft(layout.iconWidth, 'Stop icon does not shrink').toBeGreaterThanOrEqual(12)
        expect.soft(layout.iconOnFirstLine, 'Stop icon aligned with first line').toBe(true)
      }
    },
  })
}

export async function checkShared({ page, locale }: DesignContext) {
  const token = 'design-stopped-request'
  await page.route(
    (url) => url.pathname === '/api/shares/' + token,
    (route) =>
      route.fulfill({
        json: {
          share_token: token,
          conversation_title: 'Research',
          conversation_created_at: created,
          agent: { name: 'Research', description: null, image_url: null },
          shared_at: created,
          messages: [{ id: 'message', role: 'user', content: resourceName, created_at: created }],
          traces: [],
          connection_stop_notice: true,
          connection_stopped: true,
        },
      }),
  )
  await page.goto('/shared/' + token)
  const transcript = page.locator('[data-slot="moldy-shared-transcript"]')
  const note = transcript.getByRole('listitem').last()
  await expect(transcript.getByRole('listitem')).toHaveCount(2)
  await expect(note).toHaveText(
    locale === 'ko'
      ? '연결이 필요해 멈춘 요청이에요.'
      : 'This request stopped because it needed a connection.',
  )
  await measureRegion(page, transcript, 'Shared conversation', {
    check: async () => {
      const layout = await note.evaluate((node) => {
        const style = getComputedStyle(node)
        return [
          style.textAlign,
          style.paddingInlineStart === style.paddingInlineEnd,
          style.wordBreak,
        ]
      })
      expect
        .soft(layout.slice(0, 2), 'Record-wide notice has no reply gutter')
        .toEqual(['center', true])
      if (locale === 'ko') expect.soft(layout[2]).toBe('keep-all')
    },
  })
}
