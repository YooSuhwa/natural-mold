import { expect } from '../fixtures'
import { measureRegion } from './design-baseline'
import {
  created,
  requirement,
  resourceId,
  resourceName,
  type DesignContext,
} from './design-fixtures'

async function runRefusedTool(
  { page, locale }: DesignContext,
  scenario: 'failed' | 'refused' | 'skill',
) {
  const skill = scenario === 'skill'
  const definition = {
    key: 'http_request',
    display_name: 'HTTP Request',
    category: 'http',
    description: '',
    parameters: [],
    credential_definition_keys: [],
    requires_credential: false,
  }
  const tool = {
    id: resourceId,
    user_id: 'owner',
    definition_key: definition.key,
    name: 'Report search',
    parameters: {},
    credential_id: null,
    enabled: true,
    created_at: created,
    updated_at: created,
  }
  const req = requirement()
  const item = {
    ...req,
    resource: { ...req.resource, type: skill ? 'skill' : 'tool' },
    connect: skill ? { ...req.connect, kind: 'api_key', definition_key: null } : req.connect,
  }
  await page.route('**/api/tool-types', (route) => route.fulfill({ json: [definition] }))
  await page.route('**/api/tool-types/' + definition.key, (route) =>
    route.fulfill({ json: definition }),
  )
  await page.route('**/api/tools', (route) => route.fulfill({ json: [tool] }))
  await page.route('**/api/tools/' + tool.id, (route) => route.fulfill({ json: tool }))
  await page.route('**/api/resources/tool/permissions?**', (route) =>
    route.fulfill({
      json: { items: [{ id: tool.id, my_permissions: ['can_edit', 'can_use', 'can_view'] }] },
    }),
  )
  await page.route('**/api/tools/' + tool.id + '/run', (route) => {
    const code = 'credential_binding_required'
    const message = code + ': Connect first'
    const refused = scenario === 'refused'
    const connection = { requirements: [{ ...item, phase: refused ? 'admission' : 'in_run' }] }
    return route.fulfill(
      refused
        ? { status: 409, json: { error: { code, message, details: { connection } } } }
        : { json: { success: false, duration_ms: 0, error: message, connection } },
    )
  })
  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/tools')
  await page.getByRole('tab', { name: locale === 'ko' ? '설치됨' : 'Installed' }).click()
  await page.getByRole('button', { name: new RegExp(tool.name) }).click()
  const dialog = page.getByRole('dialog')
  const notices = await page.evaluateHandle(() => {
    const codes = new Set<string>()
    const observer = new MutationObserver(() => {
      for (const toast of document.querySelectorAll('[data-sonner-toast]')) {
        const code = toast.textContent?.match(/\b[a-z]+(?:_[a-z]+)+:/i)
        if (code) codes.add(code[0])
      }
    })
    observer.observe(document.body, { subtree: true, childList: true, characterData: true })
    return { codes, observer }
  })
  try {
    await dialog
      .getByRole('button', { name: locale === 'ko' ? '실행' : 'Run', exact: true })
      .click()
    const card = dialog.getByRole('region', { name: new RegExp(resourceName) })
    await expect(card.getByRole('heading')).toContainText(resourceName)
    await expect(
      card.getByText(locale === 'ko' ? /다시 요청해 주세요/ : /send your request again/),
    ).toBeVisible()
    if (!skill) await expect(card.getByRole('button', { name: resourceName })).toBeVisible()
    await measureRegion(page, card, 'Tool test connection (' + scenario + ')')
    return card
  } finally {
    const codes = await notices.evaluate(({ codes, observer }) => {
      observer.disconnect()
      return [...codes]
    })
    await notices.dispose()
    expect.soft(codes, 'No internal error code in toast').toEqual([])
  }
}

export async function checkTool(context: DesignContext) {
  await runRefusedTool(context, 'failed')
  await runRefusedTool(context, 'refused')
}

export async function checkSkill(context: DesignContext) {
  const { page, locale } = context
  const keys = (['expired', 'disabled'] as const).map((status, index) => ({
    key: 'key' + index,
    label: 'Archive ' + (index + 1),
    id: 'credential-' + index,
    status,
  }))
  const base = '**/api/skills/' + resourceId
  await page.route(base + '/credential-requirements', (route) =>
    route.fulfill({
      json: keys.map(({ key, label }) => ({
        key,
        label,
        definition_key: 'http_bearer',
        required: true,
        fields: ['token'],
        injection: 'env',
        scope: 'user',
      })),
    }),
  )
  await page.route(base + '/credential-bindings', (route) =>
    route.fulfill({
      json: keys.map(({ key, id }) => ({
        id: 'binding-' + key,
        requirement_key: key,
        credential_id: id,
        scope: 'skill',
        created_at: created,
        updated_at: created,
      })),
    }),
  )
  await page.route('**/api/credentials', (route) =>
    route.fulfill({
      json: keys.map(({ id, label, status }) => ({
        id,
        name: label,
        status,
        definition_key: 'http_bearer',
        is_system: false,
        field_keys: ['token'],
      })),
    }),
  )
  const card = await runRefusedTool(context, 'skill')
  await card.getByRole('button', { name: locale === 'ko' ? '키 등록하기' : 'Register key' }).click()
  const dialog = page.getByRole('dialog').filter({
    has: page.getByRole('heading', {
      name: locale === 'ko' ? /키 등록$/ : /^Register a key for/,
    }),
  })
  await expect(dialog.locator('label')).toHaveCount(keys.length)
  const summary = dialog.locator('[data-status="degraded"]')
  await expect(summary).toBeVisible()
  const states =
    locale === 'ko'
      ? { expired: '만료됨', disabled: '비활성' }
      : { expired: 'Expired', disabled: 'Inactive' }
  for (const { status, label } of keys) {
    const row = dialog.locator('div:has(> label)').filter({ hasText: label })
    await expect
      .soft(row.locator('[data-status="' + status + '"]:visible'), 'Bound key shows ' + status)
      .toHaveText(states[status], { timeout: 1500 })
  }
  const counter = locale === 'ko' ? '필수 자격증명 2개 미연결' : '2 required credentials missing'
  const text = await dialog.innerText()
  const guidance = (await summary.innerText()) === counter ? text.replace(counter, '') : text
  expect
    .soft(guidance, 'Dialog instructions use consistent terms')
    .not.toMatch(/자격\s*증명|\bcredentials?\b/i)
  if (locale === 'en') {
    for (const { label } of keys) {
      const action = dialog.getByRole('button', { name: new RegExp(label) })
      await expect
        .soft(action)
        .toHaveAccessibleName(new RegExp('key.*' + label, 'i'), { timeout: 1500 })
      await expect.soft(action).toHaveText(/key/i, { timeout: 1500 })
    }
  } else {
    expect
      .soft(guidance, 'Dialog instructions use consistent speech')
      .not.toMatch(/(?:니다|시오)\./)
  }
  await measureRegion(page, dialog, 'Key registration dialog', {
    reviewed: {
      reason:
        'd122b10a9 key dialog clips its long heading at 320px, has two unnamed pickers and compact touch controls. Remove each entry on repair.',
      expires: '2027-03-31',
      knownTitle: {
        selector: 'h2[data-slot="dialog-title"]',
        text: locale === 'ko' ? resourceName + ' 키 등록' : 'Register a key for ' + resourceName,
        width: 320,
      },
      unnamedPickers: 2,
      knownTouchTargets: [
        { selector: '.moldy-dialog-body button[data-slot="select-trigger"]', count: 2, height: 36 },
        {
          selector: '.moldy-dialog-body button[data-slot="button"][aria-label*="Archive "]',
          count: 2,
          height: 28,
        },
        { selector: '.moldy-dialog-body + div > button[data-slot="button"]', count: 1, height: 32 },
        { selector: 'button[data-slot="dialog-close"]', count: 1, height: 28, width: 28 },
      ],
    },
  })
}
