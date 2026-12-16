import type { Page } from '@playwright/test'
import { test, expect } from './fixtures'
import { checkInspector } from './helpers/design-inspector-cases'
import { checkDesignSurface } from './helpers/design-baseline'
import { designCases } from './helpers/design-states'
import { designPages } from './helpers/design-routes'
import type { ApprovalView } from '../src/lib/types/approval'

async function checkPendingApprovals(page: Page, locale: 'ko' | 'en') {
  const items = [1, 2].map(
    (id): ApprovalView => ({
      id: String(id),
      status: 'pending',
      source: 'chat',
      kind: 'tool',
      agent_id: 'builder',
      agent_name: '스킬 빌더',
      conversation_id: String(id),
      trigger_id: null,
      workflow_run_id: null,
      actions: [
        {
          name: 'finalize_skill',
          args: {},
          description: null,
          allowed_decisions: ['approve', 'reject'],
        },
      ],
      attempt: 1,
      policy_version: 1,
      channel: null,
      reason: null,
      created_at: new Date().toISOString(),
      expires_at: new Date(Date.now() + 3_600_000).toISOString(),
      decided_at: null,
    }),
  )
  await page.route('**/api/approvals?status=pending', (route) => route.fulfill({ json: { items } }))
  await checkDesignSurface(page, { route: '/approvals', ready: '[role="tabpanel"] > ul > li + li' })
  const inbox = page.getByRole('tabpanel')
  await expect(
    inbox.getByRole('link', { name: locale === 'ko' ? '대화 열기' : 'Open conversation' }),
  ).toHaveCount(2)
  await expect(
    inbox.getByRole('button', { name: locale === 'ko' ? '결정 보내기' : 'Send decision' }),
  ).toHaveCount(2)
}

for (const [locale, colorScheme] of [
  ['ko', 'light'],
  ['ko', 'dark'],
  ['en', 'light'],
  ['en', 'dark'],
] as const) {
  test.describe('Design system ' + locale + ' ' + colorScheme, () => {
    for (const { title, run } of designCases(locale, colorScheme)) test(title, run)
    for (const entry of designPages) {
      test(
        entry.route + ' stays readable across breakpoints ' + locale + ' ' + colorScheme,
        async ({ page }) => {
          await checkDesignSurface(page, entry, [1440, 1024, 768, 390, 320])
          await expect(page.locator('html')).toHaveAttribute('lang', locale)
          await expect(page.locator('html')).toHaveClass(new RegExp(colorScheme))
          if (entry.route === '/approvals') await checkPendingApprovals(page, locale)
        },
      )
    }
  })
}

for (const hasTouch of [false, true]) {
  test.describe('Measurement guard ' + (hasTouch ? 'touch' : 'mouse'), () => {
    test.use({ hasTouch })
    test(
      'detects clipping and small targets with ' + (hasTouch ? 'touch' : 'mouse'),
      async ({ page }) => {
        await checkInspector(page, hasTouch)
      },
    )
  })
}
