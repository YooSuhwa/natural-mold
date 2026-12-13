import { test, expect } from './fixtures'
import { checkDesignSurface } from './helpers/design-baseline'
import { designRoutes } from './helpers/design-routes'

for (const [locale, colorScheme] of [
  ['ko', 'light'],
  ['ko', 'dark'],
  ['en', 'light'],
  ['en', 'dark'],
] as const) {
  test.describe('Design system ' + locale + ' ' + colorScheme, () => {
    test.use({ hasTouch: colorScheme === 'dark' })
    for (const entry of designRoutes) {
      test(
        entry.route + ' stays readable across breakpoints ' + locale + ' ' + colorScheme,
        async ({ page, context, baseURL }) => {
          if (!baseURL) throw new Error('E2E base URL required')
          await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' })
          await context.addCookies([{ url: baseURL, name: 'moldy_locale', value: locale }])
          await checkDesignSurface(page, entry, [1440, 1024, 768, 390, 320])
          await expect(page.locator('html')).toHaveAttribute('lang', locale)
          await expect(page.locator('html')).toHaveClass(new RegExp(colorScheme))
        },
      )
    }
  })
}
