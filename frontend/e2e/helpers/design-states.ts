import { expect, test } from '../fixtures'
import type { DesignContext } from './design-fixtures'
import { designStateRoutes, designUrl } from './design-routes'
import {
  checkStart,
  checkWaits,
  checkInterrupted,
  checkNonResumable,
  checkSkipped,
  checkInterruptedList,
} from './design-chat'
import { checkManifest, checkSchedule, checkShared } from './design-settings'
import { checkTool, checkSkill } from './design-tools'

type State = (typeof designStateRoutes)[number]['states'][number]
const scenarios = {
  'Start card': checkStart,
  'Waiting, ended, queue and composer': checkWaits,
  'Interrupted connection': checkInterrupted,
  'Multiple interrupted connections': checkInterruptedList,
  'Non-resumable connection': checkNonResumable,
  'Skipped tools': checkSkipped,
  'Tool information preview': checkManifest,
  'Tool test connection': checkTool,
  'Skill key dialog': checkSkill,
  'Schedule stop reason': checkSchedule,
  'Public connection notice': checkShared,
} satisfies Record<State, (context: DesignContext) => Promise<void>>

export function designCases(locale: DesignContext['locale'], colorScheme: 'light' | 'dark') {
  test.use({ hasTouch: colorScheme === 'dark' })
  test.beforeEach(async ({ page, context, baseURL }) => {
    if (!baseURL) throw new Error('E2E base URL required')
    await page.emulateMedia({ colorScheme, reducedMotion: 'reduce' })
    await context.addCookies([{ url: baseURL, name: 'moldy_locale', value: locale }])
    expect(await page.evaluate(() => matchMedia('(pointer: coarse)').matches)).toBe(
      colorScheme === 'dark',
    )
  })

  return designStateRoutes.flatMap(({ route, states }) =>
    states.map((label) => ({
      title: label + ' ' + locale + ' ' + colorScheme,
      async run({ page, request }: Pick<DesignContext, 'page' | 'request'>) {
        await scenarios[label]({ page, request, locale })
        designUrl(route, new URL(page.url()).pathname)
        await expect(page.locator('html')).toHaveAttribute('lang', locale)
        await expect(page.locator('html')).toHaveClass(new RegExp(colorScheme))
      },
    })),
  )
}
