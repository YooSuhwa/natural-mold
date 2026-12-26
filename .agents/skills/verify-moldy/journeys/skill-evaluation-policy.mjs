export default async function ({ page, api, expect, step, messages, locale }) {
  const orgs = await api.get('/api/me/organizations')
  const org = orgs.find((entry) => entry.is_active)
  if (!org?.tenant_id) throw Error('No active company in the verification stack')
  const base = '/api/tenants/' + encodeURIComponent(org.tenant_id) + '/guardrails'
  const path = base + '/skill-agent-evaluation'
  const intake = await api.get(base + '/skill-intake')
  expect(await api.get(path)).toEqual({ enabled: true, revision: 0, invalid: false })
  const t = messages.guardrails.skillAgent
  const card = page.locator('section').filter({ has: page.getByRole('heading', { name: t.title, exact: true }) })
  const control = card.getByRole('switch', { name: t.label, exact: true })
  const save = card.getByRole('button', { name: t.save, exact: true })
  const current = (enabled) => card.getByText(t.current.replace('{value}', enabled ? t.on : t.off), { exact: true })
  await page.goto('/settings/company/guardrails')
  await expect(control).toBeVisible({ timeout: 60000 })
  await expect(page.locator('html')).toHaveAttribute('lang', locale)

  for (const [theme, revision, enabled] of [['light', 1, false], ['dark', 2, true]]) {
    await page.emulateMedia({ colorScheme: theme })
    await expect(page.locator('html')).toHaveClass(new RegExp(theme), { timeout: 30000 })
    for (const width of theme === 'light' ? [320, 390, 768, 1024, 1440] : [1440, 1024, 768, 390, 320]) {
      await page.setViewportSize({ width, height: 900 })
      await expect(control).toBeChecked({ checked: !enabled })
      await expect(current(!enabled)).toBeVisible()
      await expect(save).toBeDisabled()
      await card.scrollIntoViewIfNeeded()
      const bounds = await card.boundingBox()
      if (!bounds || bounds.x < 0 || bounds.x + bounds.width > width + 1 ||
          await card.evaluate((element) => element.scrollWidth > element.clientWidth + 1)) {
        throw Error('Company setting clipped at ' + width)
      }
      await step(theme + '-' + width, '', card)
    }
    if (theme === 'light') {
      await control.focus()
      await page.keyboard.press('Space')
      await page.keyboard.press('Tab')
      await expect(save).toBeFocused()
    } else {
      await card.getByText(t.label, { exact: true }).click()
    }
    await expect(control).toBeChecked({ checked: enabled })
    await expect(current(!enabled)).toBeVisible()
    await expect(card.getByText(t.pending.replace('{value}', enabled ? t.on : t.off), { exact: true })).toBeVisible()
    const button = await save.boundingBox()
    if (!button || button.height < 44) throw Error('The save target is too small')
    await step(theme + '-pending', '', card)
    if (theme === 'light') await page.keyboard.press('Enter')
    else await save.click()
    await expect(card.getByText(t.saved, { exact: true })).toBeVisible({ timeout: 30000 })
    await expect(current(enabled)).toBeVisible()
    await step(theme + '-saved', '', card)
    await page.reload()
    await expect(control).toBeChecked({ checked: enabled, timeout: 30000 })
    await expect(current(enabled)).toBeVisible()
    await step(theme + '-reloaded', '', card)
    expect(await api.get(path)).toEqual({ enabled, revision, invalid: false })
    expect(await api.get(base + '/skill-intake')).toEqual(intake)
  }
  return { locale, revisions: [1, 2], intakeUnchanged: true }
}
