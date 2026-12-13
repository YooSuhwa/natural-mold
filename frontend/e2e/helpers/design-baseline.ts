import AxeBuilder from '@axe-core/playwright'
import { designUrl, type DesignRoute } from './design-routes'
import { inspectDesign } from './inspect-design'
import { expect, type Page } from '@playwright/test'

export async function checkDesignSurface(
  page: Page,
  { route: pattern, ready, prepare }: DesignRoute,
  widths = [1440, 320],
) {
  const route = designUrl(pattern, prepare ? await prepare(page) : pattern)
  await page.goto(route)
  await expect(page).toHaveURL(route)
  const main = page.getByRole('main')
  await expect(main).toHaveCount(1)
  const loaded = main.locator(ready).filter({ visible: true }).first()
  for (const width of widths) {
    await page.setViewportSize({ width, height: 900 })
    await expect(loaded).toBeVisible()
    await expect(main.locator('[data-slot="skeleton"]:visible')).toHaveCount(0)
    await expect(page).toHaveURL(route)
    await expect(page.getByRole('heading', { level: 1 })).toHaveCount(1)
    await expect(main.locator('h1:visible')).toHaveCount(1)
    await expect(main.getByRole('heading', { level: 1 })).toBeVisible()
    await expect(main.locator('[data-error-kind]:visible')).toHaveCount(0)
    await page.evaluate(() => document.fonts.ready)
    await expect.poll(() => main.evaluate(inspectDesign)).toEqual([])
    const report = await new AxeBuilder({ page })
      .exclude('nextjs-portal')
      .withRules([
        'button-name',
        'link-name',
        'aria-hidden-focus',
        'aria-allowed-role',
        'aria-required-attr',
        'label',
        'nested-interactive',
        'landmark-one-main',
        'color-contrast',
        'image-alt',
      ])
      .analyze()
    expect(report.violations.map((v) => [v.id, v.nodes.map((n) => n.target)])).toEqual([])
  }
}
