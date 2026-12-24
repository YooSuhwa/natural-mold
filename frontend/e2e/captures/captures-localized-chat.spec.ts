import en from '../../messages/en.json'
import ko from '../../messages/ko.json'
import { LOCALE_COOKIE_NAME } from '../../src/i18n/locales'
import { API_BASE, apiGetJson, apiPostJson, expect, loginApi, test } from '../fixtures'
import { scriptedModelId } from '../helpers/scripted-model'
import { installDocxSkill } from '../langgraph-v3-helpers'
import meeting from './meeting-agenda.cjs'
import reports from './weekly-report.cjs'
import { checkCapture, examples } from './shareable.cjs'

const locale = process.env.E2E_FIXTURE_LOCALE === 'en' ? 'en' : 'ko'
test.use({ locale: locale === 'en' ? 'en-US' : 'ko-KR', viewport: { width: 1600, height: 1024 } })

for (const [title, journey] of [
  ['meeting agenda and persisted chat', meeting],
  ['weekly report approval, download and rejection', reports],
] as const) {
  test(title, async ({ baseURL, context, page, request }, testInfo) => {
    test.setTimeout(180_000)
    if (!baseURL) throw new Error('The capture requires a frontend URL.')
    await context.addCookies([{ name: LOCALE_COOKIE_NAME, value: locale, url: baseURL }])
    const csrf = await loginApi(request)
    const api = {
      get: (url: string) => apiGetJson(request, API_BASE + url),
      post: (url: string, data: Record<string, unknown>) =>
        apiPostJson(request, API_BASE + url, csrf, data),
    }
    const step = async (name: string) => {
      await expect(page.locator('html')).toHaveAttribute('lang', locale)
      await checkCapture(page.locator('body'))
      await page.screenshot({
        path: testInfo.outputPath(`${locale}-${name}.png`),
        style: 'nextjs-portal{display:none}',
      })
    }
    await journey({
      page,
      context,
      api,
      step,
      expect,
      locale,
      example: examples[locale],
      messages: locale === 'en' ? en : ko,
      scriptedModelId: () => scriptedModelId(request),
      installDocumentSkill: async () => (await installDocxSkill(request, csrf)).skillId,
      apiUrl: API_BASE,
      outDir: testInfo.outputDir,
    })
  })
}
