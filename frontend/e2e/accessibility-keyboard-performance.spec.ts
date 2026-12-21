import AxeBuilder from '@axe-core/playwright'

import { E2E_USER_NAME, expect, test } from './fixtures'
import {
  mainNavigation,
  openMainAgentsMenu,
  openMainConversation,
} from './helpers/open-main-conversation'
import { ONBOARDING_DISMISSED_FLAG, SUPER_USER_WELCOMED_FLAG } from '../src/lib/auth/session-flags'

const REPRESENTATIVE_ROUTES = ['/', '/agents', '/marketplace', '/settings'] as const

type RuntimePerformance = {
  cumulativeLayoutShift: number
  domContentLoadedMs: number
  longestTaskMs: number
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(
    ({ onboardingDismissedFlag, superUserWelcomedFlag }) => {
      window.sessionStorage.setItem(onboardingDismissedFlag, '1')
      window.sessionStorage.setItem(superUserWelcomedFlag, '1')

      const metrics = {
        cumulativeLayoutShift: 0,
        longestTaskMs: 0,
      }
      Object.defineProperty(window, '__moldyPerformanceMetrics', {
        configurable: true,
        value: metrics,
      })

      new PerformanceObserver((entries) => {
        for (const entry of entries.getEntries()) {
          const shift = entry as PerformanceEntry & { hadRecentInput?: boolean; value?: number }
          if (!shift.hadRecentInput) metrics.cumulativeLayoutShift += shift.value ?? 0
        }
      }).observe({ type: 'layout-shift', buffered: true })

      new PerformanceObserver((entries) => {
        for (const entry of entries.getEntries()) {
          metrics.longestTaskMs = Math.max(metrics.longestTaskMs, entry.duration)
        }
      }).observe({ type: 'longtask', buffered: true })
    },
    {
      onboardingDismissedFlag: ONBOARDING_DISMISSED_FLAG,
      superUserWelcomedFlag: SUPER_USER_WELCOMED_FLAG,
    },
  )
})

test('keyboard users can skip repeated navigation and return focus to the main content', async ({
  page,
  errors,
}) => {
  await openMainConversation(page)
  const main = page.getByRole('main')
  const { search, separate, more, agents } = mainNavigation(page)

  await page.keyboard.press('Tab')
  const skipLink = page.getByRole('link', { name: '본문으로 건너뛰기' })
  await expect(skipLink).toBeFocused()
  await expect(skipLink).toBeVisible()

  await page.keyboard.press('Enter')
  await expect(main).toBeFocused()
  for (const control of [search, separate, more]) {
    await page.keyboard.press('Tab')
    await expect(control).toBeFocused()
  }
  await page.keyboard.press('Enter')
  await expect(more).toHaveAttribute('aria-expanded', 'true')
  await expect(agents).toBeFocused()
  await expect(agents).toHaveAttribute('href', '/agents')
  await page.keyboard.press('Enter')
  await expect(page).toHaveURL('/agents')
  await expect(page.getByRole('heading', { name: `${E2E_USER_NAME}님` })).toBeVisible()

  expect(errors.console).toEqual([])
  expect(errors.network).toEqual([])
})

test('main access reports its menu state and restores keyboard focus', async ({ page, errors }) => {
  await openMainConversation(page)
  const access = page.getByRole('main').getByRole('button', { name: /메인 대화 액세스/ })
  const menu = page.getByRole('menu')
  await expect(access).toHaveAttribute('aria-expanded', 'false')
  await access.focus()
  await page.keyboard.press('ArrowDown')
  await expect(menu).toBeVisible()
  await expect(access).toHaveAttribute('aria-expanded', 'true')
  await expect(menu.getByRole('menuitem', { name: /^읽기 전용/ })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(menu).toBeHidden()
  await expect(access).toHaveAttribute('aria-expanded', 'false')
  await expect(access).toBeFocused()
  expect(errors.console).toEqual([])
  expect(errors.network).toEqual([])
})

for (const route of REPRESENTATIVE_ROUTES) {
  test(`${route} has no serious accessibility violations`, async ({ page, errors }, testInfo) => {
    if (route === '/') await openMainConversation(page)
    else await page.goto(route)
    await expect(page.getByRole('main')).toBeVisible()

    if (route === '/agents')
      await expect(page.getByRole('heading', { name: `${E2E_USER_NAME}님` })).toBeVisible()
    const results = await new AxeBuilder({ page })
      .withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
      .analyze()
    const blockingViolations = results.violations.filter(
      ({ impact }) => impact === 'serious' || impact === 'critical',
    )

    await testInfo.attach('axe-results', {
      body: Buffer.from(JSON.stringify(results, null, 2)),
      contentType: 'application/json',
    })
    expect(blockingViolations).toEqual([])
    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  })
}

for (const [route, name, heading] of [
  ['/', 'main conversation', '메인 대화'],
  ['/agents', 'dashboard', `${E2E_USER_NAME}님`],
] as const) {
  test(
    name + ' stays within interaction and layout stability budgets',
    async ({ page, errors }) => {
      await page.goto(route)
      await expect(page.getByRole('heading', { name: heading })).toBeVisible()
      if (route === '/') {
        await openMainAgentsMenu(page)
        await page.keyboard.press('Escape')
        const { more } = mainNavigation(page)
        await expect(more).toHaveAttribute('aria-expanded', 'false')
        await expect(more).toBeFocused()
      }
      await page.evaluate(
        () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
          ),
      )

      const metrics = await page.evaluate<RuntimePerformance>(() => {
        const navigation = performance.getEntriesByType('navigation')[0] as
          | PerformanceNavigationTiming
          | undefined
        const runtime = (
          window as Window & {
            __moldyPerformanceMetrics?: {
              cumulativeLayoutShift: number
              longestTaskMs: number
            }
          }
        ).__moldyPerformanceMetrics
        return {
          cumulativeLayoutShift: runtime?.cumulativeLayoutShift ?? 0,
          domContentLoadedMs: navigation?.domContentLoadedEventEnd ?? Number.POSITIVE_INFINITY,
          longestTaskMs: runtime?.longestTaskMs ?? 0,
        }
      })

      expect(metrics.cumulativeLayoutShift).toBeLessThanOrEqual(0.1)
      expect(metrics.domContentLoadedMs).toBeLessThan(5_000)
      expect(metrics.longestTaskMs).toBeLessThan(500)
      expect(errors.console).toEqual([])
      expect(errors.network).toEqual([])
    },
  )
}
