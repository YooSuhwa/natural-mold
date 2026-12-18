import { randomUUID } from 'node:crypto'
import { z } from 'zod'

import { API_BASE, apiGetJson, apiPostJson, expect, loginApi, test } from './fixtures'
import { scriptedModelId } from './helpers/scripted-model'

const id = z.object({ id: z.uuid() })

test('new agents inherit both messaging switches on and keep the peer choice separate', async ({
  page,
}, testInfo) => {
  const request = page.request
  const csrf = await loginApi(request)
  const agent = id.parse(
    await apiPostJson(request, API_BASE + '/api/agents', csrf, {
      name: '기획자 ' + randomUUID().slice(0, 8),
      identity_mode: 'fixed',
      model_id: await scriptedModelId(request),
      system_prompt: '고객 의견을 요약합니다.',
    }),
  )
  const url = API_BASE + '/api/agents/' + agent.id + '/team-policy'
  const initial = z
    .object({
      revision: z.literal(0),
      budget_enabled: z.boolean(),
      team_parent: z.null(),
      team_peer: z.null(),
      ceiling: z.object({ team_parent: z.boolean(), team_peer: z.boolean() }),
      effective: z.object({ team_parent: z.boolean(), team_peer: z.boolean() }),
    })
    .parse(await apiGetJson(request, url))
  await page.goto('/agents/' + agent.id + '/settings')
  const parent = page.getByRole('switch', { name: '메인에게 메시지 보내기' })
  const peer = page.getByRole('switch', { name: '하위 에이전트끼리 메시지 보내기' })
  const profile = testInfo.project.metadata.teamMessaging
  expect(initial.budget_enabled).toBe(profile !== 'zero')
  expect(initial.ceiling).toEqual({ team_parent: profile !== 'off', team_peer: profile !== 'off' })
  const warning = page.getByText(/협업 예산이 없어/)
  if (profile === 'zero') await expect(warning).toBeVisible()
  else await expect(warning).toHaveCount(0)
  expect(initial.effective).toEqual(initial.ceiling)
  await expect(parent).toBeChecked({ checked: initial.ceiling.team_parent })
  await expect(peer).toBeChecked({ checked: initial.ceiling.team_peer })
  if (!initial.ceiling.team_parent) {
    await expect(parent).toBeDisabled()
    await expect(peer).toBeDisabled()
    await peer.scrollIntoViewIfNeeded()
    await expect(peer).toBeInViewport()
    const denied = await request.put(url, {
      headers: csrf,
      data: { revision: 0, team_parent: true, team_peer: null },
    })
    expect(denied.status()).toBe(422)
    return
  }
  expect(initial.effective).toEqual({ team_parent: true, team_peer: true })
  await parent.focus()
  await page.keyboard.press('Space')
  await expect
    .poll(() => apiGetJson(request, url))
    .toMatchObject({ revision: 1, team_parent: false, team_peer: null })
  await page.reload()
  await expect(parent).not.toBeChecked()
  await expect(peer).toBeChecked()
  await page.getByRole('button', { name: '메인에게 메시지 보내기 초기화' }).click()
  await expect
    .poll(() => apiGetJson(request, url))
    .toMatchObject({ revision: 2, team_parent: null, team_peer: null })
  await expect(parent).toBeChecked()
  await expect(peer).toBeChecked()
  await peer.click()
  await expect
    .poll(() => apiGetJson(request, url))
    .toMatchObject({
      revision: 3,
      team_parent: null,
      team_peer: false,
      effective: { team_parent: true, team_peer: false },
    })
  await page.reload()
  await peer.scrollIntoViewIfNeeded()
  await expect(peer).toBeInViewport()
  await expect(parent).toBeInViewport()
  await expect(parent).toBeChecked()
  await expect(peer).not.toBeChecked()
})
