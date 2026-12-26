import { randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { createServer } from 'node:http'
import type { APIRequestContext, Locator, Page } from '@playwright/test'
import { z } from 'zod'

import { supportsWebGL } from '../../src/lib/agents/avatar-capture'
import { API_BASE, apiJson, apiPostJson, expect, type CsrfHeaders } from '../fixtures'

export const resource = z.object({ id: z.string().uuid() })
export const slow = { timeout: 60_000 }

export function button(scope: Page | Locator, name: string) {
  return scope.getByRole('button', { name, exact: true })
}

export async function clickForResponse(page: Page, control: Locator, method: string, path: string) {
  const [response] = await Promise.all([
    page.waitForResponse((reply) => {
      const url = new URL(reply.url())
      return (
        url.origin === new URL(API_BASE).origin &&
        decodeURIComponent(url.pathname) === path &&
        reply.request().method() === method
      )
    }, slow),
    control.click(slow),
  ])
  return response
}

export async function openNewAgentToolSettings(page: Page, id: string) {
  await page.goto('/agents/' + id + '/settings')
  if (!(await page.evaluate(supportsWebGL))) return
  const avatar = page.locator('img[src*="/api/agents/' + id + '/image"]')
  const pending = page
    .getByRole('status')
    .filter({ hasText: '프로필 사진에 아직 이 외형이 담기지 않았어요.' })
  await expect(
    avatar.or(pending).first(),
    '첫 프로필 사진 저장이 끝나면 도구 설정을 편집합니다.',
  ).toBeAttached(slow)
}

export async function startDesk(accounts: Map<string, string> = new Map()) {
  const visits: string[] = []
  const desk = createServer((req, res) => {
    const account = accounts.size ? accounts.get(req.headers.authorization ?? '') : '공용 자료실'
    visits.push(account ?? '알 수 없는 계정')
    res.setHeader('Content-Type', 'application/json')
    if (!account || req.method !== 'GET' || req.url !== '/desk') {
      res.writeHead(403).end('{}')
      return
    }
    res.end(JSON.stringify({ desk: account }))
  })
  desk.listen(0, '127.0.0.1')
  await once(desk, 'listening')
  const address = desk.address()
  if (!address || typeof address === 'string') throw new Error('자료실의 로컬 주소가 없습니다.')
  return {
    visits,
    close: () => desk[Symbol.asyncDispose](),
    async createTool(request: APIRequestContext, csrf: CsrfHeaders) {
      const name = '자료실 현황 ' + randomUUID().slice(0, 8)
      return resource.extend({ name: z.literal(name) }).parse(
        await apiPostJson(request, API_BASE + '/api/tools', csrf, {
          name,
          definition_key: 'http_request',
          parameters: { method: 'GET', url: 'http://127.0.0.1:' + address.port + '/desk' },
        }),
      )
    },
  }
}

export async function openTool(page: Page, tool: { name: string; id: string }) {
  await page.goto('/tools')
  const installed = page.getByRole('tab', { name: '설치됨' })
  await installed.click(slow)
  await expect(installed).toHaveAttribute('aria-selected', 'true', slow)
  await page
    .getByRole('button')
    .filter({ has: page.getByText(tool.name, { exact: true }) })
    .click(slow)
  const dialog = page.getByRole('dialog', { name: tool.name, exact: true })
  const run = button(dialog, '실행')
  await expect(run).toBeEnabled(slow)
  return {
    result: dialog.locator('pre'),
    async run() {
      const path = '/api/tools/' + tool.id + '/run'
      return apiJson(await clickForResponse(page, run, 'POST', path), '자료실 현황 조회')
    },
  }
}
