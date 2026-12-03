import assert from 'node:assert/strict'
import { readFile, writeFile } from 'node:fs/promises'
import { createRequire } from 'node:module'
import { browserSession, openRoom, roomForm, roomRegion } from './timeline_browser_session.mjs'

const { chromium, expect } = createRequire(new URL('../../frontend/package.json', import.meta.url))('@playwright/test')
const config = JSON.parse(await readFile(process.argv[2], 'utf8'))
const browser = await chromium.launch()
const timeout = { timeout: 45_000 }
try {
  const requester = await browserSession(browser, config, config.requester, config.api_url, { width: 390, height: 844 })
  const manager = await browserSession(browser, config, config.manager, config.second_api_url, { width: 1280, height: 900 })
  await Promise.all([requester, manager].map(actor => openRoom(actor, config.room)))
  const dialog = page => page.getByRole('dialog', { name: '업무 현황' })
  const row = (page, text) => dialog(page).locator('[data-room-work-target]').filter({ hasText: text })
  const ask = async text => {
    const form = roomForm(requester.page)
    await form.getByRole('textbox', { name: '룸에 보낼 메시지' }).fill(text)
    await form.getByRole('button', { name: '에이전트에게 요청', exact: true }).click()
    await form.getByRole('button', { name: '보내기', exact: true }).click()
    await expect(dialog(requester.page)).toBeVisible(timeout)
    return row(requester.page, text)
  }
  const first = '지난달 환불 사유를 확인해 주세요'
  const own = await ask(first)
  await expect(own.getByText('이 요청을 누구에게 맡길까요?')).toBeVisible(timeout)
  await manager.page.getByRole('button', { name: '업무 현황', exact: true }).click()
  const peer = row(manager.page, first)
  await expect(peer).toBeVisible(timeout)
  await expect(peer.getByRole('button', { name: /에게 맡기기$/ })).toHaveCount(0)
  await own.getByRole('button', { name: '요청 취소' }).click()
  await expect(own).toHaveCount(0, timeout)
  await requester.page.keyboard.press('Escape')
  const second = await ask('환불 유형별 표를 만들어 주세요')
  await second.getByRole('button', { name: /에게 맡기기$/ }).first().click()
  await expect(second.getByRole('button', { name: /에게 맡기기$/ })).toHaveCount(0, timeout)
  await requester.page.keyboard.press('Escape')
  const cards = roomRegion(requester.page).locator('article[data-room-assignment-id][data-room-assignment-status="completed"]')
  await expect(cards).toHaveCount(1, timeout)
  const wire = requester.wire.report()
  assert.equal(wire.completedCommands, 4)
  await Promise.all([requester.wire.close(), manager.wire.close()])
  await writeFile(config.evidence, JSON.stringify({ sessions: 2, requester_width: 390, requester_commands: wire.completedCommands, peer_choices: 0, completed_assignments: 1 }))
} finally {
  await browser.close()
}
