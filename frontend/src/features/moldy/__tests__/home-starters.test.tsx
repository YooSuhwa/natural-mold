import { afterEach, expect, it, vi } from 'vitest'
import { act } from 'react'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import { MoldyHome } from '../home'

const active = vi.hoisted(() => ({ org: 'first' }))
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }))
vi.mock('@/lib/auth/session', () => ({ useSession: () => ({ data: { id: 'me' } }) }))
vi.mock('@/lib/hooks/use-organizations', () => ({
  useActiveOrganization: () => ({ activeOrganization: { id: active.org } }),
}))
vi.mock('@/lib/chat/use-document-uploads', () => ({ useDocumentUploads: () => null }))
vi.mock('@/components/chat/moldy-chat', () => ({ MoldyChat: () => null }))

const home = {
  status: 'ready',
  models: [{ id: 'model', display_name: 'Default' }],
  main_generation: 0,
  main_conversation_id: null,
  execution_conversation_id: null,
  capabilities: { main_context_v1: true, protected_text_actions: [] },
}
const path = '/api/moldy/home/starters'
const prompt = '최근 대화 5개를 보여 줘'
const approval = '내 승인을 기다리는 일이 있는지 알려 줘'
const projects = '참여 중인 프로젝트를 보여 줘'
afterEach(() => {
  active.org = 'first'
  vi.restoreAllMocks()
  vi.unstubAllEnvs()
})

it('inserts allowed suggestions without sending, overwriting or exposing any labels', async () => {
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockImplementation(async (url) =>
      url === path ? { recent: true, projects: false, pending: true } : home,
    )
  const user = userEvent.setup()
  render(<MoldyHome />)
  await user.click(await screen.findByRole('button', { name: prompt }))
  const box = screen.getByRole('textbox')
  expect(box).toHaveValue(prompt)
  await waitFor(() => expect(box).toHaveFocus())
  expect(screen.queryByRole('button', { name: projects })).toBeNull()
  expect(screen.getByRole('button', { name: approval })).toBeDisabled()
  expect(api.mock.calls.map(([url]) => url)).not.toContain('/api/moldy/sessions')
})

it('keeps the new-user composer usable if starter discovery fails', async () => {
  vi.stubEnv('NEXT_PUBLIC_MOLDY_SUPPORT_URL', 'mailto:help@example.test')
  const api = vi.spyOn(client, 'apiFetch').mockImplementation(async (url) => {
    if (url === path) throw new Error('no reply')
    return home
  })
  const user = userEvent.setup()
  render(<MoldyHome />)
  const box = await screen.findByRole('textbox')
  await waitFor(() => expect(api.mock.calls.some(([url]) => url === path)).toBe(true))
  await user.type(box, '내 초안')
  expect(box).toHaveValue('내 초안')
  expect(screen.getByText(/AI가 답변을 작성합니다/)).toBeVisible()
  expect(screen.getByRole('link', { name: '문의하기' })).toHaveAttribute(
    'href',
    'mailto:help@example.test',
  )
  expect(screen.queryByRole('button', { name: prompt })).toBeNull()
})

it('ignores a late result after switching organizations', async () => {
  let resolve!: (value: unknown) => void
  const first = new Promise<unknown>((done) => {
    resolve = done
  })
  let requests = 0
  vi.spyOn(client, 'apiFetch').mockImplementation(async (url) => {
    if (url !== path) return home
    requests++
    return active.org === 'first' ? first : { projects: true, pending: false, recent: false }
  })
  const { rerender } = render(<MoldyHome />)
  await screen.findByRole('textbox')
  await waitFor(() => expect(requests).toBe(1))
  active.org = 'second'
  rerender(<MoldyHome />)
  await screen.findByRole('button', { name: projects })
  await act(async () => {
    resolve({ recent: true, pending: true, projects: false })
    await first
  })
  expect(screen.queryByRole('button', { name: prompt })).toBeNull()
  expect(screen.queryByRole('button', { name: approval })).toBeNull()
  expect(screen.getByRole('button', { name: projects })).toBeEnabled()
  expect(requests).toBe(2)
})

it('shows the AI disclosure before a new user sends their first message', async () => {
  vi.stubEnv('NEXT_PUBLIC_MOLDY_SUPPORT_URL', '')
  vi.spyOn(client, 'apiFetch').mockImplementation(async (url) =>
    url === path ? { recent: false, projects: false, pending: false } : home,
  )
  render(<MoldyHome />)
  await screen.findByRole('textbox')
  expect(screen.getByText(/AI가 답변을 작성합니다/)).toBeVisible()
  expect(screen.queryByRole('link', { name: '문의하기' })).not.toBeInTheDocument()
})
