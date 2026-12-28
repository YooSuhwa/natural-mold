import { randomUUID } from 'node:crypto'
import type { Page } from '@playwright/test'
import { z } from 'zod'

import ko from '../messages/ko.json'
import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiJson,
  apiPostJson,
  dismissWelcomeDialogs,
  expect,
  loginApi,
  test,
} from './fixtures'
import {
  button,
  clickForResponse,
  openTool,
  resource,
  slow,
  startDesk,
} from './helpers/gateway-accounts'
import { MEMBER_NAME, registerOrgMember } from './helpers/member-session'

const service = 'http_bearer'
const labels = ko.orgAdmin.memberRemoval
const person = resource.extend({ email: z.string() })
const orgs = z.array(resource.extend({ is_active: z.boolean() }))
const owned = z.array(resource.extend({ name: z.string() }))

test('remove a member with a connected account and keep the tool for its new owner', async ({
  browser,
  page,
  request,
  baseURL,
}) => {
  test.setTimeout(240_000)
  const admin = await loginApi(request)
  const org = orgs
    .parse(await apiGetJson(request, API_BASE + '/api/me/organizations'))
    .find((item) => item.is_active)
  if (!org) throw new Error('활성 조직이 없습니다.')
  const names = new Map<string, string>()
  const desk = await startDesk(names)
  const options = { baseURL, locale: 'ko-KR', timezoneId: 'Asia/Seoul' }
  const contexts = [await browser.newContext(options), await browser.newContext(options)]
  async function join(page: Page) {
    await dismissWelcomeDialogs(page)
    const { csrf_token } = await registerOrgMember(page, request, admin)
    const csrf = { 'X-CSRF-Token': csrf_token }
    await apiPostJson(page.request, API_BASE + '/api/me/active-org', csrf, { org_id: org?.id })
    return { csrf, ...person.parse(await apiGetJson(page.request, API_BASE + '/api/auth/me')) }
  }
  let cleanup: (() => Promise<void>) | undefined
  try {
    const [member, colleague] = await Promise.all(contexts.map((context) => context.newPage()))
    const leaver = await join(member)
    const heir = await join(colleague)
    const { csrf } = leaver
    const label = '담당자 열람 계정 ' + randomUUID().slice(0, 8)
    const token = 'sample-' + randomUUID()
    names.set('Bearer ' + token, label)
    const key = resource.parse(
      await apiPostJson(member.request, API_BASE + '/api/credentials', csrf, {
        name: label,
        definition_key: service,
        data: { token },
      }),
    )
    const tool = await desk.createTool(member.request, csrf)
    const mode = { credential_mode: 'per_user', credential_definition_key: service }
    await apiJson(
      await member.request.put(API_BASE + '/api/tools/' + tool.id + '/credential-mode', {
        headers: csrf,
        data: mode,
      }),
      '개인 계정 설정',
    )
    await apiJson(
      await member.request.put(API_BASE + '/api/credential-bindings/tool/' + tool.id, {
        headers: csrf,
        data: { credential_id: key.id },
      }),
      '담당자 계정 연결',
    )
    const used = await openTool(member, tool)
    expect(await used.run()).toMatchObject({ success: true, result: { body: { desk: label } } })

    await page.goto('/settings/organization/members')
    await expect(page.getByRole('table')).toBeVisible(slow)
    const row = page.getByRole('row').filter({ hasText: leaver.email })
    const next = button(page, '다음')
    while (!(await row.count()) && (await next.isEnabled())) {
      const first = page.getByRole('row').nth(1)
      const prior = await first.innerText()
      await next.click()
      await expect(first).not.toHaveText(prior)
    }
    await button(row, ko.orgAdmin.members.actions.remove).click(slow)
    const wizard = page.getByRole('dialog')
    const account = wizard.getByRole('row').filter({ hasText: label })
    await button(account, labels.resources.action.delete).click(slow)
    const owner = labels.resources.ownerFor.replace('{name}', tool.name)
    await wizard.getByRole('combobox', { name: owner, exact: true }).fill(heir.email)
    await wizard.getByRole('option').filter({ hasText: heir.email }).click(slow)
    await button(wizard, labels.next).click(slow)
    await button(wizard, labels.next).click(slow)
    await wizard.getByRole('textbox').fill('담당 업무 종료')
    const removed = await clickForResponse(
      page,
      button(wizard, labels.submit),
      'POST',
      '/api/orgs/' + org.id + '/members/' + leaver.id + '/removal',
    )
    expect(removed.ok(), await removed.text()).toBe(true)
    await expect(page.getByText(labels.done.replace('{name}', MEMBER_NAME))).toBeVisible(slow)
    await expect(wizard).toHaveCount(0, slow)
    cleanup = () => apiDeleteOk(colleague.request, API_BASE + '/api/tools/' + tool.id, heir.csrf)

    const mine = owned.parse(await apiGetJson(colleague.request, API_BASE + '/api/tools'))
    expect(mine.map((item) => item.id)).toContain(tool.id)
    const visits = [...desk.visits]
    const handed = await openTool(colleague, tool)
    expect(await handed.run()).toMatchObject({
      success: false,
      error: expect.stringContaining('credential_binding_required'),
    })
    await expect(handed.result).toContainText('내 계정을 먼저 연결해 주세요', slow)
    expect(desk.visits).toEqual(visits)
  } finally {
    await desk.close()
    await cleanup?.()
    await Promise.all(contexts.map((context) => context.close()))
  }
})
