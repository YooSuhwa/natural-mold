import { QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { NextIntlClientProvider } from 'next-intl'

import { SkillsPageClient } from '@/app/skills/_components/skills-page-client'
import { SESSION_QUERY_KEY } from '@/lib/auth/session'
import { organizationQueryKeys } from '@/lib/query-keys/organizations'
import ko from '../../messages/ko.json'
import en from '../../messages/en.json'
import { server } from '../setup'
import { createTestQueryClient, render, screen, userEvent, waitFor, within } from '../test-utils'
import { makeOrganization } from '../unit/hooks/organization-fixtures'

const messages = { ko, en }
const actor = { id: 'user-1' }
const org = makeOrganization({ capabilities_enforced: true, capabilities: ['cap_create_skill'] })
const organizations = '*/api/me/organizations'
const upload = { name: ko.skill.studio.list.uploadPackage }

afterEach(cleanup)
afterAll(() => {
  vi.resetModules()
})

beforeEach(() => {
  server.use(
    http.get('*/api/skills', () => HttpResponse.json([])),
    http.get(organizations, () => HttpResponse.json([org])),
  )
})

function renderList(client = createTestQueryClient(), locale: keyof typeof messages = 'ko') {
  render(
    <QueryClientProvider client={client}>
      <NextIntlClientProvider locale={locale} messages={messages[locale]}>
        <SkillsPageClient />
      </NextIntlClientProvider>
    </QueryClientProvider>,
  )
  return client
}

async function expectReadOnlyList(t = ko.skill) {
  expect(await screen.findByText(t.empty.title)).toBeVisible()
  expect(
    screen.queryByRole('button', { name: t.studio.list.uploadPackage }),
  ).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: t.firstSkill })).not.toBeInTheDocument()
}

describe.each(['ko', 'en'] as const)('package inspection in %s', (locale) => {
  it.each(['organization', 'session'])(
    'waits for the %s before accepting a file',
    async (pending) => {
      const t = messages[locale].skill
      const user = userEvent.setup()
      const client = createTestQueryClient()
      const delayed = Promise.withResolvers<Response>()
      const waitForOrg = pending === 'organization'
      if (waitForOrg) client.setQueryData(SESSION_QUERY_KEY, actor)
      else client.setQueryData(organizationQueryKeys.mine, [org])
      server.use(
        http.get(waitForOrg ? organizations : '*/api/auth/me', () => delayed.promise),
        http.get('*/api/skill-intakes/capabilities', () =>
          HttpResponse.json({ mode: 'enforce', stopped: false, sources: ['upload'] }),
        ),
        http.get('*/api/skill-intakes', () => HttpResponse.json([])),
        http.post('*/api/skill-intakes', () =>
          HttpResponse.json({ id: 'inspection' }, { status: 202 }),
        ),
      )
      renderList(client, locale)
      try {
        await expectReadOnlyList(t)
      } finally {
        delayed.resolve(HttpResponse.json(waitForOrg ? [org] : actor))
      }

      const opener = await screen.findByRole('button', { name: t.studio.list.uploadPackage })
      expect(screen.getByRole('button', { name: t.firstSkill })).toBeEnabled()
      opener.focus()
      await user.keyboard('{Enter}')
      const dialog = within(await screen.findByRole('dialog'))
      const file = new File(['sample'], 'weekly.zip', { type: 'application/zip' })
      await user.upload(dialog.getByLabelText(t.createDialog.package.submit), file)
      expect(dialog.getByText(file.name)).toBeVisible()
      const requests = vi.spyOn(globalThis, 'fetch')
      try {
        await user.click(await dialog.findByRole('button', { name: t.intake.inspect }))
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
        const submitted = requests.mock.calls.find(
          ([url, init]) => String(url).endsWith('/api/skill-intakes') && init?.method === 'POST',
        )?.[1]?.body
        expect(submitted instanceof FormData && submitted.get('file')).toBe(file)
      } finally {
        requests.mockRestore()
      }
    },
  )
})

it.each(['account', 'organization', 'permission'])(
  'clears selected files on a change of %s',
  async (scope) => {
    const client = renderList()
    const user = userEvent.setup()
    await user.click(await screen.findByRole('button', upload))
    const file = new File(['sample'], 'private.zip')
    await user.upload(await screen.findByLabelText('업로드'), file)
    expect(screen.getByText(file.name)).toBeVisible()
    act(() => {
      if (scope === 'organization') {
        client.setQueryData(organizationQueryKeys.mine, [{ ...org, id: 'org-2' }])
      } else if (scope === 'permission') {
        client.setQueryData(organizationQueryKeys.mine, [{ ...org, capabilities: [] }])
      } else {
        client.setQueryData(SESSION_QUERY_KEY, { id: 'user-2' })
      }
    })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    if (scope === 'permission') {
      await expectReadOnlyList()
      act(() => {
        client.setQueryData(organizationQueryKeys.mine, [org])
      })
    }
    await user.click(await screen.findByRole('button', upload))
    expect(await screen.findByLabelText('업로드')).toHaveValue('')
    expect(screen.queryByText(file.name)).not.toBeInTheDocument()
  },
)

it('does not offer creation when no organization is active', async () => {
  const client = createTestQueryClient()
  client.setQueryData(SESSION_QUERY_KEY, actor)
  client.setQueryData(organizationQueryKeys.mine, [{ ...org, is_active: false }])
  renderList(client)
  await expectReadOnlyList()
})

it.each([organizations, '*/api/auth/me'])(
  'keeps the list visible and retries %s before allowing creation',
  async (path) => {
    const user = userEvent.setup()
    server.use(http.get(path, () => HttpResponse.json({}, { status: 503 }), { once: true }))
    renderList()
    const error = await screen.findByRole('alert')
    await expectReadOnlyList()
    await user.click(within(error).getByRole('button', { name: '다시 시도' }))
    expect(await screen.findByRole('button', upload)).toBeEnabled()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  },
)
