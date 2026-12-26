import { NextIntlClientProvider } from 'next-intl'
import { QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, expect, it, vi } from 'vitest'
import {
  createTestQueryClient,
  render,
  screen,
  userEvent,
  waitFor,
} from '../../../../tests/test-utils'
import en from '../../../../messages/en.json'
import { SkillAgentEvaluationPolicy } from './skill-agent-evaluation-policy'

const stub = vi.hoisted(() => ({
  request: vi.fn<(path: string, options: RequestInit) => Promise<Response>>(),
  user: 'member',
  tenant: 'company',
  org: 'team',
}))
vi.mock('@/lib/api/client', async (original) => ({
  ...(await original<typeof import('@/lib/api/client')>()),
  apiFetchResponse: stub.request,
}))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: stub.user } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: stub.org, tenant_id: stub.tenant } }),
}))

const policy = (enabled: boolean, version: number, invalid = false) =>
  Response.json(
    { enabled, revision: version, invalid },
    { headers: { ETag: '"v' + version + '"' } },
  )
const failure = (status: number) =>
  Response.json({ error: { code: 'failed', message: 'private detail' } }, { status })
const path = '/api/tenants/company/guardrails/skill-agent-evaluation'
const form = (admin = true) => <SkillAgentEvaluationPolicy isAdmin={admin} tenantId={stub.tenant} />
const toggle = () => screen.findByRole('switch', { name: '실제 실행 평가 허용' })
const button = () => screen.getByRole('button', { name: '실제 실행 평가 설정 저장' })

beforeEach(() => {
  stub.user = 'member'
  stub.tenant = 'company'
  stub.org = 'team'
  stub.request.mockReset()
})

it('keeps the saved value until a keyboard edit is saved, then refreshes only this company’s availability', async () => {
  const pending = Promise.withResolvers<Response>()
  stub.request.mockResolvedValueOnce(policy(true, 0)).mockReturnValueOnce(pending.promise)
  const cache = createTestQueryClient()
  const key = (tenant: string) => [
    'skills',
    'sample',
    'evaluations',
    tenant,
    'team',
    'member',
    true,
    'agent-availability',
  ]
  cache.setQueryData(key('company'), { available: true })
  cache.setQueryData(key('elsewhere'), { available: true })
  render(<QueryClientProvider client={cache}>{form()}</QueryClientProvider>)
  const control = await toggle()
  expect(control).toBeChecked()
  expect(button()).toBeDisabled()
  await userEvent.tab()
  expect(control).toHaveFocus()
  await userEvent.keyboard('[Space]')
  expect(control).not.toBeChecked()
  expect(screen.getByText('저장된 설정은 허용이에요.')).toBeVisible()
  expect(screen.getByRole('status')).toHaveTextContent('저장하면 차단으로 바뀌어요.')
  await userEvent.tab()
  await userEvent.keyboard('[Enter]')
  expect(await screen.findByText('설정을 저장하고 있어요.')).toHaveRole('status')
  expect(button()).toBeDisabled()
  expect(control).toHaveAttribute('aria-disabled', 'true')
  await userEvent.click(control)
  expect(control).not.toBeChecked()
  expect(stub.request).toHaveBeenCalledWith(path, {
    method: 'PUT',
    headers: { 'If-Match': '"v0"' },
    body: '{"enabled":false}',
  })
  pending.resolve(policy(false, 1))
  expect(await screen.findByText('실제 실행 평가 설정을 저장했어요.')).toBeVisible()
  expect(screen.getByText('저장된 설정은 차단이에요.')).toBeVisible()
  expect(cache.getQueryState(key('company'))?.isInvalidated).toBe(true)
  expect(cache.getQueryState(key('elsewhere'))?.isInvalidated).toBe(false)
})

it('shows a readable English value for a company member without any write controls', async () => {
  stub.request.mockResolvedValueOnce(policy(false, 2))
  render(
    <NextIntlClientProvider locale="en" messages={en}>
      {form(false)}
    </NextIntlClientProvider>,
  )
  expect(await screen.findByText('Saved setting is off.')).toBeVisible()
  expect(screen.getByText('Only company admins can change this setting.')).toBeVisible()
  expect(screen.queryByRole('switch')).not.toBeInTheDocument()
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
})

it.each([412, 428])(
  'requires review of the latest setting and keeps the chosen draft after %s',
  async (status) => {
    stub.request
      .mockResolvedValueOnce(policy(true, 0))
      .mockResolvedValueOnce(failure(status))
      .mockResolvedValueOnce(policy(true, 2))
      .mockResolvedValueOnce(policy(false, 3))
    render(form())
    await userEvent.click(await toggle())
    await userEvent.click(button())
    expect(await screen.findByRole('alert')).toHaveTextContent('내가 선택한 값은 차단이에요.')
    expect(screen.queryByText('private detail')).not.toBeInTheDocument()
    expect(screen.queryByText('실제 실행 평가 설정 저장')).not.toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: '내 선택 유지' }))
    expect(await toggle()).not.toBeChecked()
    await userEvent.click(button())
    expect(await screen.findByText('저장된 설정은 차단이에요.')).toBeVisible()
    expect(stub.request).toHaveBeenLastCalledWith(
      path,
      expect.objectContaining({ headers: { 'If-Match': '"v2"' } }),
    )
  },
)

it('requires a valid version and an explicit save to repair an unreadable setting', async () => {
  const pending = Promise.withResolvers<Response>()
  stub.request
    .mockReturnValueOnce(pending.promise)
    .mockResolvedValueOnce(policy(false, 0, true))
    .mockResolvedValueOnce(policy(false, 1))
  render(form())
  expect(screen.getByRole('status')).toHaveTextContent('불러오고 있어요')
  pending.resolve(Response.json({ enabled: true, invalid: false }))
  expect(await screen.findByRole('alert')).toHaveTextContent('불러오지 못했어요')
  expect(screen.queryByRole('switch')).not.toBeInTheDocument()
  await userEvent.click(screen.getByRole('button', { name: '설정 다시 불러오기' }))
  expect(await toggle()).not.toBeChecked()
  expect(screen.getByRole('alert')).toHaveTextContent('복구할 수 있어요')
  await userEvent.click(button())
  expect(await screen.findByText('실제 실행 평가 설정을 저장했어요.')).toBeVisible()
  expect(screen.queryByRole('alert')).not.toBeInTheDocument()
})

it('preserves a draft after a failed save and stops editing if permission is lost', async () => {
  stub.request
    .mockResolvedValueOnce(policy(false, 1))
    .mockResolvedValueOnce(failure(503))
    .mockResolvedValueOnce(failure(403))
  render(form())
  await userEvent.click(await toggle())
  await userEvent.click(button())
  expect(await screen.findByRole('alert')).toHaveTextContent('저장하지 못했어요')
  expect(await toggle()).toBeChecked()
  await userEvent.click(button())
  expect(await screen.findByText('설정을 저장할 권한을 확인해 주세요.')).toBeVisible()
  expect(screen.queryByRole('switch')).not.toBeInTheDocument()
  expect(screen.queryByText('private detail')).not.toBeInTheDocument()
})

it.each(['user', 'tenant', 'org'] as const)(
  'discards the previous draft when the %s changes',
  async (field) => {
    stub.request.mockResolvedValueOnce(policy(false, 1)).mockResolvedValueOnce(policy(false, 1))
    const view = render(form())
    await userEvent.click(await toggle())
    expect(button()).toBeEnabled()
    stub[field] = 'other'
    view.rerender(form())
    await waitFor(() => expect(screen.getByRole('switch')).not.toBeChecked())
    expect(button()).toBeDisabled()
  },
)
