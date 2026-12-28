import { execFileSync } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { createServer } from 'node:http'
import path from 'node:path'
import { z } from 'zod'

import {
  API_BASE,
  apiDeleteOk,
  apiGetJson,
  apiJson,
  apiPostJson,
  expect,
  loginApi,
  test,
} from './fixtures'
import { observeApprovalCard } from './helpers/approval-card-observations'
import { captureResourcePage } from './helpers/capture-resource-page'
import { openNewAgentToolSettings } from './helpers/gateway-accounts'
import { scriptedModelId } from './helpers/scripted-model'

const resource = z.object({ id: z.string().uuid() })
const agent = z.object({ tools: z.array(resource.extend({ pinned: z.boolean().optional() })) })
const slow = { timeout: 90_000 }

function catalog(agentId: string, port: number, action: 'seed' | 'cleanup') {
  const backend = process.env.MOLDY_BACKEND_SOURCE_ROOT ?? path.resolve('../backend')
  return execFileSync(
    process.env.MOLDY_GATE_PYTHON ?? path.join(backend, '.venv/bin/python'),
    [path.resolve('e2e/helpers/tool-search-catalog.py'), agentId, String(port), action],
    { encoding: 'utf8' },
  )
}

test('pin search approve and run one of 400 tools by name', async ({
  page,
  request,
  errors,
}, testInfo) => {
  test.setTimeout(240_000)
  const csrf = await loginApi(request)
  const { id } = resource.parse(
    await apiPostJson(request, API_BASE + '/api/agents', csrf, {
      name: '도서관 자료 검색 도우미',
      model_id: await scriptedModelId(request),
      system_prompt: '도서관 대출 현황을 조회합니다.',
    }),
  )
  const url = API_BASE + '/api/agents/' + id
  const visits: string[] = []
  const library = createServer((req, res) => {
    visits.push(req.url ?? '')
    res.setHeader('Content-Type', 'application/json')
    res.end(JSON.stringify({ book: req.url === '/library/0' ? 'BOOK-731' : 'unavailable' }))
  })
  library.listen(0, '127.0.0.1')
  await once(library, 'listening')
  const address = library.address()
  if (!address || typeof address === 'string') throw new Error('Missing local library port')
  let account: string | undefined
  let bookSearch: string | undefined
  const tools = API_BASE + '/api/tools'
  const accountLabel = '도서관 열람 계정'
  const accounts = API_BASE + '/api/credentials'
  try {
    account = resource.parse(
      await apiPostJson(request, accounts, csrf, {
        name: accountLabel,
        definition_key: 'http_bearer',
        data: { token: randomUUID() },
      }),
    ).id
    bookSearch = resource.parse(
      await apiPostJson(request, tools, csrf, {
        name: 'lookup_library_book',
        definition_key: 'http_request',
        description: 'Check library book availability. 도서관 대출 가능 도서를 확인합니다.',
        parameters: { method: 'GET', url: 'http://127.0.0.1:' + address.port + '/library/0' },
        credential_id: account,
      }),
    ).id
    const entries = z
      .array(z.string().uuid())
      .length(399)
      .parse(JSON.parse(catalog(id, address.port, 'seed')))
    const ids = [bookSearch, ...entries]
    const attached = await request.put(url, { headers: csrf, data: { tool_ids: ids } })
    expect(agent.parse(await apiJson(attached, 'attach library catalog')).tools).toHaveLength(400)
    await openNewAgentToolSettings(page, id)
    const pin = page.getByRole('button', {
      name: 'library_catalog_001 도구를 에이전트에 항상 표시',
      exact: true,
    })
    await expect(pin).toHaveAttribute('aria-pressed', 'false', slow)
    await pin.click()
    const saved = page.waitForResponse(
      (r) => r.url() === url && r.request().method() === 'PUT',
      slow,
    )
    await page.getByRole('button', { name: '저장', exact: true }).click()
    const updated = agent.parse(await apiJson(await saved, 'pin library catalog'))
    expect(updated.tools.find((tool) => tool.id === ids[1])?.pinned).toBe(true)
    await page.reload()
    await expect(pin).toHaveAttribute('aria-pressed', 'true', slow)
    await captureResourcePage({ page, testInfo, state: 'tool-search-pinned', evidence: pin })

    const conversation = resource.parse(
      await apiPostJson(request, url + '/conversations', csrf, {
        title: '도서관 대출 현황',
      }),
    )
    await page.goto('/agents/' + id + '/conversations/' + conversation.id)
    const composer = page.locator('textarea[data-moldy-composer-input="true"]').last()
    await expect(composer).toBeVisible(slow)
    await composer.fill('도서관의 대출 가능 도서를 검색해서 알려줘')
    const card = page.getByRole('group', { name: '도구 사용 승인이 필요합니다', exact: true })
    const observer = observeApprovalCard(page, {
      apiBase: API_BASE,
      conversationId: conversation.id,
      agentId: id,
    })
    try {
      await composer.press('Enter')
      await expect(card).toContainText('lookup_library_book', slow)
    } catch (error) {
      await observer.attachOnFailure(testInfo).catch(() => undefined)
      throw error
    } finally {
      observer.dispose()
    }
    await expect(card).toContainText(accountLabel)
    await expect(card).toContainText('실행할 도구와 요청 내용을 확인하세요.')
    await page.mouse.move(0, 0)
    await expect(card).toContainText('http://127.0.0.1:' + address.port)
    await expect(card).not.toContainText('call_tool')
    expect(visits).toEqual([])
    const approve = card.getByTestId('approval-approve-button')
    await captureResourcePage({ page, testInfo, state: 'tool-search-approval', evidence: approve })
    await approve.click()
    const answer = page.getByText(
      /대출 가능한 도서 번호는 BOOK-731입니다[.] 첫 도구 목록은 \d+토큰입니다/,
    )
    await expect(answer).toBeVisible(slow)
    const tokens = Number((await answer.innerText()).match(/(\d+)토큰/)?.[1])
    expect(tokens).toBeGreaterThan(0)
    expect(tokens).toBeLessThanOrEqual(10_000)
    await expect
      .poll(
        () =>
          apiGetJson(request, API_BASE + '/api/conversations/' + conversation.id + '/runs/active'),
        slow,
      )
      .toBeNull()
    await expect(page.locator('[data-moldy-stop-button="true"]:visible')).toHaveCount(0, slow)
    const uncertain = page.getByText('결과 미확인', { exact: true })
    await expect(uncertain).toHaveCount(0, slow)
    await errors.expectReadyForReload(conversation.id)
    await page.reload()
    await expect(answer).toBeVisible(slow)
    await expect(uncertain).toHaveCount(0, slow)
    expect(visits).toEqual(['/library/0'])
    await captureResourcePage({ page, testInfo, state: 'tool-search-result', evidence: answer })
    expect(errors.console).toEqual([])
    expect(errors.network).toEqual([])
  } finally {
    library.close()
    try {
      await apiDeleteOk(request, url, csrf)
    } finally {
      catalog(id, address.port, 'cleanup')
      if (bookSearch) await apiDeleteOk(request, tools + '/' + bookSearch, csrf)
      if (account) await apiDeleteOk(request, accounts + '/' + account, csrf)
    }
  }
})
