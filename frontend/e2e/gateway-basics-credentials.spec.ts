import { z } from 'zod'

import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  dismissWelcomeDialogs,
  expect,
  loginApi,
  test,
} from './fixtures'
import { createGatewayChat, expectAnswer, ready, send } from './helpers/gateway-basics'

const systemKeys = z.array(
  z.object({
    id: z.string(),
    name: z.string(),
    definition_key: z.string(),
    is_system: z.boolean(),
  }),
)

test('답변 도중 시스템 모델 키를 저장해도 같은 실행이 끝나고 후속 질문에 답한다', async ({
  page,
  request,
  errors,
}) => {
  test.setTimeout(160_000)
  const chat = await createGatewayChat(request, '모델 설정과 진행 중인 답변')
  const name = '모델 설정 확인 ' + Date.now()
  const url = API_BASE + '/api/system-credentials'
  const key = async () =>
    systemKeys.parse(await apiGetJson(request, url)).find((item) => item.name === name)
  const settings = await page.context().newPage()
  try {
    await dismissWelcomeDialogs(settings)
    await settings.goto('/settings/system-credentials')
    await settings.getByRole('button', { name: '시스템 자격증명 추가' }).first().click()
    const dialog = settings.getByRole('dialog')
    await dialog.getByText('OpenAI', { exact: true }).click()
    await dialog.getByLabel('이름').fill(name)
    await dialog.locator('input[type="password"]').first().fill('e2e-fixture-input')

    await page.goto(chat.path)
    const first = await send(page, chat.id, 'E2E_VISUAL_SLOW_STREAM')
    await expect(page.locator('[data-moldy-message-role="assistant"]').last()).toContainText(
      'E2E visual',
      ready,
    )
    expect(await chat.run(first.runId)).toMatchObject({ status: 'running' })
    const [saved] = await Promise.all([
      settings.waitForResponse(
        (response) => response.url() === url && response.request().method() === 'POST',
      ),
      dialog.getByRole('button', { name: '자격증명 저장' }).click(),
    ])
    expect(saved.ok()).toBe(true)
    expect(await chat.run(first.runId)).toMatchObject({ status: 'running' })
    await expect(settings.getByText('자격증명이 저장되었습니다')).toBeVisible(ready)
    await settings.reload()
    await expect(settings.locator('li').filter({ hasText: name })).toBeVisible(ready)
    expect(await key()).toMatchObject({ definition_key: 'openai', is_system: true })

    const answer =
      'E2E visual stream fixture is still running; the assistant response is partial, the thread remains active, and the capture should show an in-progress message before the remaining chunks arrive; visual stream fixture complete.'
    await expectAnswer(page, chat, first.runId, answer)
    await errors.expectCompletedStream(first.request)
    await errors.expectReadyForReload(chat.id)
    await page.reload()
    await expect(page.getByText(answer, { exact: true })).toBeVisible(ready)
    const next = await send(page, chat.id, 'E2E_TOKEN_USAGE_STREAM')
    await expectAnswer(page, chat, next.runId, 'E2E token usage isolated conversation response.')
    await errors.expectCompletedStream(next.request)
    expect(
      (await chat.messages()).filter(
        (message) => message.role === 'assistant' && message.content === answer,
      ),
    ).toHaveLength(1)
    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  } finally {
    await settings.close()
    const created = await key()
    if (created) await apiDeleteOk(request, url + '/' + created.id, await loginApi(request))
    await chat.dispose()
  }
})
