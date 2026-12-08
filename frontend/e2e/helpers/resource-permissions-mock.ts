import type { Page } from '@playwright/test'

export const OWNER_PERMISSIONS = [
  'can_use',
  'can_view',
  'can_view_config',
  'can_edit',
  'can_share',
  'can_revoke',
  'can_delete',
] as const

export async function mockOwnerResourcePermissions(page: Page): Promise<void> {
  await page.route('**/api/resources/*/permissions?*', (route) => {
    const ids = new URL(route.request().url()).searchParams.getAll('ids')
    return route.fulfill({
      json: { items: ids.map((id) => ({ id, my_permissions: [...OWNER_PERMISSIONS] })) },
    })
  })
}
