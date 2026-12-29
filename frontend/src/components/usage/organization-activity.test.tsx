import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { NextIntlClientProvider } from 'next-intl'
import { beforeEach, expect, it, vi } from 'vitest'

import ko from '../../../messages/ko.json'
import { OrganizationActivity } from './organization-activity'

const { fetchActivity, organization, tenant } = vi.hoisted(() => ({
  fetchActivity: vi.fn(),
  tenant: { id: 'company', access: 'member' },
  organization: { id: 'org-one', name: '예시 조직', tenant_id: 'company', roles: ['admin'] },
}))

vi.mock('@/lib/api/client', () => ({ apiFetch: fetchActivity }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'user-one' } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: organization }),
  useTenantOverview: () => ({ data: tenant }),
}))

const range = { from: '2026-02-01', to: '2026-02-28' }
function show() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const panel = (period: typeof range) => (
    <NextIntlClientProvider messages={ko} locale="ko" timeZone="UTC">
      <QueryClientProvider client={client}>
        <OrganizationActivity range={period} />
      </QueryClientProvider>
    </NextIntlClientProvider>
  )
  const view = render(panel(range))
  return { ...view, changeRange: (period: typeof range) => view.rerender(panel(period)) }
}

beforeEach(() => {
  organization.roles = ['admin']
  tenant.id = organization.tenant_id
  tenant.access = 'member'
  fetchActivity.mockReset().mockImplementation(async (path: string) => {
    const { pathname, searchParams } = new URL(path, 'https://app.example.org')
    expect(pathname).toMatch(/^\/api\/orgs\/org-one\/usage\//)
    expect(searchParams.get('from')).toBe(range.from)
    expect(searchParams.get('to')).toBe(range.to)
    if (pathname.endsWith('/calls')) {
      const call = {
        calls: 1,
        sends: 2,
        failed: 1,
        cost_usd: 0,
        cache_read_tokens: 67,
        p50_ms: 12,
        p95_ms: 28,
      }
      return {
        total_cost_usd: 4.25,
        items:
          searchParams.get('group_by') === 'model'
            ? [{ ...call, key: 'Acme Model', unknown_cost_calls: 0 }]
            : [
                { ...call, key: 'chat', unknown_cost_calls: 0 },
                { ...call, key: 'memory', unknown_cost_calls: 1 },
              ],
      }
    }
    if (pathname.endsWith('/attempts')) {
      const next = searchParams.get('cursor') === 'next+page'
      return {
        next_cursor: next ? null : 'next+page',
        items: [
          {
            purpose: 'chat',
            model: 'Acme',
            transport: 'direct',
            status: 'failed',
            error_kind: 'server',
            http_status: 503,
            provider_request_id: next ? 'older-request' : 'recent-request',
            first_token_ms: null,
            cost_source: 'unknown',
            run_id: next ? null : '37df8b95-f8d2-46c2-b45b-2f699af8eec0',
          },
        ],
      }
    }
    if (pathname.endsWith('/tools')) {
      return {
        items: [
          {
            name: 'mail',
            resource_key: 'send',
            calls: 3,
            success: 1,
            refused: 1,
            unknown: 1,
            p50_ms: 122,
          },
        ],
      }
    }
    if (pathname.endsWith('/approvals')) {
      return {
        items: [
          { risk_tier: 2, asked: 4, approved: 2, rejected: 1, expired: 1, p50_seconds: 29.981 },
        ],
      }
    }
    throw new Error('unexpected activity path')
  })
})

it('keeps zero cost distinct from missing cost and groups by the requested key', async () => {
  const user = userEvent.setup()
  show()
  expect(await screen.findByText('$4.25')).toBeVisible()
  const chat = screen.getByRole('row', { name: /채팅/ })
  const memory = screen.getByRole('row', { name: /메모리/ })
  expect(within(chat).getByText('$0.00')).toBeVisible()
  expect(within(memory).getByText('미확인')).toBeVisible()
  expect(within(chat).getByText('67')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '모델별' }))
  expect(await screen.findByText('Acme Model')).toBeVisible()
})

it('names a cost without a purpose apart from a model without a name', async () => {
  const user = userEvent.setup()
  fetchActivity.mockResolvedValue({
    total_cost_usd: 2.5,
    items: [
      {
        key: 'unlisted',
        calls: 0,
        sends: 0,
        failed: 0,
        cost_usd: 2.5,
        unknown_cost_calls: 0,
        cache_read_tokens: 0,
        p50_ms: null,
        p95_ms: null,
      },
    ],
  })
  show()
  expect(await screen.findByRole('row', { name: /^용도 기록 없음 .*\$2\.50/ })).toBeVisible()
  expect(screen.getByText(/‘용도 기록 없음’으로 표시/)).toBeVisible()
  await user.click(screen.getByRole('button', { name: '모델별' }))
  expect(await screen.findByRole('row', { name: /^모델 정보 없음 / })).toBeVisible()
  expect(screen.queryByRole('row', { name: /^용도 기록 없음 / })).not.toBeInTheDocument()
})

it.each([
  ['completed', '성공'],
  ['canceled', '취소'],
  ['unknown', '미확인'],
  ['conflict', '미확인'],
])('shows the %s result of a paid evaluation in words', async (status, words) => {
  const user = userEvent.setup()
  const answer = fetchActivity.getMockImplementation()
  fetchActivity.mockImplementation(async (path: string) => {
    const page = await answer?.(path)
    if (!path.includes('/attempts')) return page
    const paid = { purpose: 'skill_eval_paid', status, error_kind: null, cost_source: null }
    return { ...page, items: [{ ...page.items[0], ...paid }] }
  })
  show()
  await user.click(screen.getByRole('tab', { name: '전송 내역' }))
  const row = within(await screen.findByRole('row', { name: /유료 스킬 평가/ }))
  expect(row.getByText(words)).toBeVisible()
})

it('paginates attempts and shows receipts and approval decisions on the same screen', async () => {
  const user = userEvent.setup()
  organization.roles = ['auditor']
  show()
  await user.click(screen.getByRole('tab', { name: '전송 내역' }))
  expect(await screen.findByText('recent-request')).toBeVisible()
  const failed = within(screen.getByRole('row', { name: /recent-request/ }))
  expect(failed.getByText('공급자 서버 오류')).toBeVisible()
  expect(failed.getByText('503')).toBeVisible()
  expect(failed.getByText('37df8b95-f8d2-46c2-b45b-2f699af8eec0')).toBeVisible()
  await user.click(screen.getByRole('button', { name: '더 보기' }))
  expect(await screen.findByText('older-request')).toBeVisible()
  expect(screen.queryByRole('button', { name: '더 보기' })).not.toBeInTheDocument()
  await user.click(screen.getByRole('tab', { name: '도구' }))
  expect(await screen.findByText('mail')).toBeVisible()
  await user.click(screen.getByRole('tab', { name: '승인' }))
  expect(await screen.findByText('25%')).toBeVisible()
  expect(screen.getByText('30초')).toBeVisible()
})

it('starts the new period without the previous attempt pages or cursor', async () => {
  const user = userEvent.setup()
  const view = show()
  await user.click(screen.getByRole('tab', { name: '전송 내역' }))
  await user.click(await screen.findByRole('button', { name: '더 보기' }))
  expect(await screen.findByText('older-request')).toBeVisible()
  const next = { from: '2026-03-01', to: '2026-03-31' }
  fetchActivity.mockImplementation(async (path: string) => {
    const { pathname, searchParams } = new URL(path, 'https://app.example.org')
    expect(pathname).toBe('/api/orgs/org-one/usage/attempts')
    expect(searchParams.get('from')).toBe(next.from)
    expect(searchParams.get('to')).toBe(next.to)
    expect(searchParams.has('cursor')).toBe(false)
    return { items: [], next_cursor: null }
  })
  view.changeRange(next)
  expect(await screen.findByText('선택한 기간에 표시할 내역이 없습니다.')).toBeVisible()
  expect(screen.queryByText('recent-request')).not.toBeInTheDocument()
  expect(screen.queryByText('older-request')).not.toBeInTheDocument()
  expect(screen.queryByRole('button', { name: '더 보기' })).not.toBeInTheDocument()
})

it('does not request organization details without oversight access', () => {
  organization.roles = ['member']
  const { container } = show()
  expect(container).toBeEmptyDOMElement()
  expect(fetchActivity).not.toHaveBeenCalled()
})

it('retries a failed request without showing the empty state as a result', async () => {
  const user = userEvent.setup()
  fetchActivity.mockRejectedValueOnce(new Error('temporarily unavailable'))
  show()
  expect(await screen.findByRole('alert')).toHaveTextContent('조직 사용량을 불러오지 못했습니다.')
  expect(screen.queryByText('선택한 기간에 표시할 내역이 없습니다.')).not.toBeInTheDocument()
  await user.click(screen.getByRole('button', { name: '다시 시도' }))
  expect(await screen.findByText('$4.25')).toBeVisible()
})

it('shows a company auditor only their current organization', async () => {
  organization.roles = ['member']
  tenant.access = 'auditor'
  tenant.id = 'prior-company'
  const stale = show()
  expect(stale.container).toBeEmptyDOMElement()
  stale.unmount()
  tenant.id = organization.tenant_id
  show()
  expect(await screen.findByText('$4.25')).toBeVisible()
})
