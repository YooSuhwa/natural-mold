import type { Page } from '@playwright/test'

export function userMessageBubble(page: Page, text: string) {
  return page.locator('[data-moldy-message-role="user"][data-moldy-message-id]').filter({
    has: page.getByText(text, { exact: true }),
  })
}
