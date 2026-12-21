import type { Page, Response } from '@playwright/test'
import ko from '../../messages/ko.json'
import { API_BASE, expect, isRecord } from '../fixtures'

const contextual = {
  recent: '최근 대화 5개를 보여 줘',
  projects: '참여 중인 프로젝트를 보여 줘',
  pending: '내 승인을 기다리는 일이 있는지 알려 줘',
}
const defaults = ['자료를 요약해 줘', '보고서 초안을 써 줘', '몰디 사용법을 알려 줘']

export function mainNavigation(page: Page, labels = ko.moldyHome) {
  const header = page.getByRole('main').locator('[data-main-header]')
  return {
    search: header.getByRole('button', { name: labels.search, exact: true }),
    separate: header.getByRole('button', { name: labels.nav.separate, exact: true }),
    more: header.getByRole('button', { name: labels.nav.more, exact: true }),
    agents: page.getByRole('menu').getByRole('menuitem', { name: labels.agents, exact: true }),
  }
}

export async function openMainAgentsMenu(page: Page, labels = ko.moldyHome) {
  const { more, agents } = mainNavigation(page, labels)
  await more.click()
  await expect(more).toHaveAttribute('aria-expanded', 'true')
  await expect(agents).toBeVisible()
  await expect(agents).toHaveAttribute('href', '/agents')
  return agents
}

export async function openMainConversation(page: Page) {
  const home = API_BASE + '/api/moldy/home'
  const responses = new Map<string, Response>()
  function observe(response: Response) {
    const url = response.url()
    if (response.request().method() === 'GET' && (url === home || url === home + '/starters')) {
      responses.set(url, response)
    }
  }

  async function read(path: string) {
    await expect.poll(() => responses.has(path)).toBe(true)
    const response = responses.get(path)
    if (!response) throw new Error('Missing home response')
    expect(response.status()).toBe(200)
    expect(response.headers()['cache-control']).toBe('no-store')
    const data: unknown = await response.json()
    if (!isRecord(data)) throw new Error('Expected a home response object')
    return data
  }

  page.on('response', observe)
  try {
    await page.goto('/')
    const main = page.getByRole('main')
    await expect(main.getByRole('heading', { name: '메인 대화', exact: true })).toBeVisible()
    if (process.env.PW_SKIP_BACKEND === '1') return
    const current = await read(home)
    if (current.status !== 'ready' || current.main_conversation_id != null) return
    const flags = await read(home + '/starters')
    const prompts = Object.entries(contextual).flatMap(([key, label]) => {
      expect(typeof flags[key]).toBe('boolean')
      return flags[key] ? [label] : []
    })
    const ordered = [...prompts, ...defaults].slice(0, 3)
    for (const label of [...Object.values(contextual), ...defaults]) {
      const button = main.getByRole('button', { name: label, exact: true })
      if (ordered.includes(label)) await expect(button).toBeVisible()
      else await expect(button).toHaveCount(0)
    }
  } finally {
    page.off('response', observe)
  }
}
