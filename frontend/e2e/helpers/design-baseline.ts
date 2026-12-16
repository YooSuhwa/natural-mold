import AxeBuilder from '@axe-core/playwright'
import { designUrl, type DesignRoute } from './design-routes'
import { inspectDesign, type DesignInspection } from './inspect-design'
import { expect, test, type Locator, type Page } from '@playwright/test'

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
    await expect.poll(() => main.evaluate(inspectDesign, { checkText: true })).toEqual([])
    const report = await designAxe(page).analyze()
    expect(report.violations.map((v) => [v.id, v.nodes.map((n) => n.target)])).toEqual([])
  }
}

function designAxe(page: Page) {
  return new AxeBuilder({ page })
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
}

export type DesignLocale = 'ko' | 'en'

type ReviewedIssues = Omit<DesignInspection, 'checkText'> & {
  reason: string
  expires: string
  unnamedPickers?: number
}

export async function measureRegion(
  page: Page,
  region: Locator,
  description: string,
  options: { check?: (width: number) => Promise<void>; reviewed?: ReviewedIssues } = {},
) {
  const { check, reviewed } = options
  if (reviewed) {
    expect(Date.parse(reviewed.expires), reviewed.reason).toBeGreaterThan(Date.now())
    test.info().annotations.push({ type: 'known design issue', description: reviewed.reason })
  }
  for (const width of [1440, 320]) {
    await page.setViewportSize({ width, height: 900 })
    await expect(region, description).toBeVisible()
    await page.evaluate(() => document.fonts.ready)
    const label = description + ' at ' + width + 'px'
    await expect
      .configure({ soft: true })
      .poll(() => region.evaluate(inspectDesign, { checkText: true, ...reviewed }), {
        message: label,
        timeout: 1500,
      })
      .toEqual([])
    expect.soft(await regionViolations(page, region, reviewed?.unnamedPickers), label).toEqual([])
    if (check) await check(width)
  }
}

export async function checkVisibleControl(control: Locator, description: string) {
  await expect(control, description).toBeVisible()
  await expect.soft(control, description).toBeInViewport({ ratio: 1, timeout: 1500 })
  await expect
    .configure({ soft: true })
    .poll(
      () =>
        control.evaluate((node) => {
          const rect = node.getBoundingClientRect()
          return node.contains(
            document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2),
          )
        }),
      { message: description + ' is reachable', timeout: 1500 },
    )
    .toBe(true)
}

export async function regionViolations(page: Page, region: Locator, unnamedPickers = 0) {
  await region.evaluate((node) => node.setAttribute('data-e2e-design-scan', ''))
  try {
    const report = await designAxe(page).include('[data-e2e-design-scan]').analyze()
    const pickers = unnamedPickers
      ? await region
          .locator('button[data-slot="select-trigger"][role="combobox"]')
          .evaluateAll((nodes) => nodes.filter((n) => n.id).map((n) => '#' + CSS.escape(n.id)))
      : []
    const issues = report.violations.flatMap(({ id, nodes }) =>
      nodes
        .filter(
          ({ target }) =>
            !(
              id === 'button-name' &&
              pickers.length === unnamedPickers &&
              target.length === 1 &&
              typeof target[0] === 'string' &&
              pickers.includes(target[0])
            ),
        )
        .map(({ target }) => [id, target]),
    )
    return issues
  } finally {
    await region.evaluate((node) => node.removeAttribute('data-e2e-design-scan'))
  }
}
