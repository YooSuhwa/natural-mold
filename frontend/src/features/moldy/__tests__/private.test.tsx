import { act } from '@testing-library/react'
import { it, expect, vi, afterEach } from 'vitest'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import * as client from '@/lib/api/client'
import { PrivateDialog } from '../private'

const uid = crypto.randomUUID()
const base = '/api/moldy/private/sessions'
const props = { model: { id: 'model', display_name: 'scripted' }, disabled: false }
const opened = {
  session_id: uid,
  lease: crypto.randomUUID(),
  expires_at: new Date(Date.now() + 100000).toISOString(),
  revision: 0,
  pending: false,
  messages: [],
}
const replied = {
  ...opened,
  revision: 1,
  messages: [
    { role: 'user', text: 'synthetic tab marker' },
    { role: 'assistant', text: 'private response' },
  ],
}
const storageKey = 'moldy.private.resume.v1'
afterEach(() => {
  vi.restoreAllMocks()
  sessionStorage.removeItem(storageKey)
})
it('requires an explicit start and never stores messages or a live lease in browser storage', async () => {
  const user = userEvent.setup()
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockResolvedValueOnce(opened)
    .mockResolvedValueOnce(replied)
    .mockResolvedValueOnce(undefined)
  render(<PrivateDialog {...props} />)
  await user.click(screen.getByRole('button', { name: '시크릿 대화' }))
  expect(await screen.findByText(/24시간이 지나면/)).toBeVisible()
  expect(api).not.toHaveBeenCalled()
  await user.click(screen.getByRole('button', { name: '시크릿 대화 시작' }))
  const input = await screen.findByRole('textbox')
  await user.type(input, 'synthetic tab marker{Enter}')
  expect(await screen.findByText(/private response/)).toBeVisible()
  expect(sessionStorage.getItem(storageKey)).toBe('open')
  expect(JSON.stringify(localStorage)).not.toContain('synthetic tab marker')
  await user.click(screen.getByRole('button', { name: '시크릿 대화 종료' }))
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
  expect(api.mock.calls.map(([path, options]) => [path, options?.method])).toEqual([
    [base, 'POST'],
    [base + '/' + uid + '/runs', 'POST'],
    [base + '/' + uid, 'DELETE'],
  ])
  expect(sessionStorage.getItem(storageKey)).toBeNull()
  expect(screen.queryByText(/private response/)).toBeNull()
})
it('a duplicated tab cannot request the current history', async () => {
  sessionStorage.setItem(storageKey, 'open')
  const api = vi.spyOn(client, 'apiFetch')
  render(<PrivateDialog {...props} />)
  expect(await screen.findByRole('button', { name: '시크릿 대화 시작' })).toBeVisible()
  expect(screen.queryByRole('textbox')).toBeNull()
  expect(api).not.toHaveBeenCalled()
})
it('exchanges the resume reference once on reload and releases a different one on pagehide', async () => {
  const ref = crypto.randomUUID()
  sessionStorage.setItem(storageKey, uid + '.' + ref)
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockResolvedValueOnce(replied)
    .mockResolvedValueOnce(undefined)
  render(<PrivateDialog {...props} />)
  expect(await screen.findByText(/private response/)).toBeVisible()
  expect(api.mock.calls[0][0]).toBe(base + '/' + uid + '/resume')
  expect(api.mock.calls[0][1]?.headers).toEqual({ 'X-Moldy-Private-Tab': ref })
  act(() => {
    window.dispatchEvent(new Event('pagehide'))
  })
  await waitFor(() => expect(screen.queryByText(/private response/)).toBeNull())
  expect(api.mock.calls[1][0]).toBe(base + '/' + uid + '/release')
  expect(api.mock.calls[1][1]?.keepalive).toBe(true)
  const resume = JSON.parse(String(api.mock.calls[1][1]?.body)).resume
  expect(resume).not.toBe(opened.lease)
  expect(resume).not.toBe(ref)
  expect(sessionStorage.getItem(storageKey)).toBe(uid + '.' + resume)
})

it('clears prior messages, draft and restore handle when the company policy changes', async () => {
  const user = userEvent.setup()
  const api = vi
    .spyOn(client, 'apiFetch')
    .mockResolvedValueOnce(replied)
    .mockRejectedValueOnce(new client.ApiError(409, 'MOLDY_PRIVATE_UNAVAILABLE', 'unavailable'))
  render(<PrivateDialog {...props} />)
  await user.click(screen.getByRole('button', { name: '시크릿 대화' }))
  await user.click(screen.getByRole('button', { name: '시크릿 대화 시작' }))
  expect(await screen.findByText(/private response/)).toBeVisible()
  await user.type(screen.getByRole('textbox'), 'secret draft{Enter}')
  await waitFor(() => expect(api).toHaveBeenCalledTimes(2))
  expect(screen.queryByText(/private response/)).toBeNull()
  expect(screen.queryByText('synthetic tab marker')).toBeNull()
  expect(screen.queryByDisplayValue('secret draft')).toBeNull()
  expect(sessionStorage.getItem(storageKey)).toBeNull()
  expect(screen.getByText('이 탭에서는 이전 시크릿 대화를 열 수 없어요.')).toBeVisible()
})

it.each([true, false])(
  'revalidates a concealed tab before showing messages, revoked=%s',
  async (revoked) => {
    const user = userEvent.setup()
    const api = vi.spyOn(client, 'apiFetch').mockResolvedValueOnce(replied)
    const response = Promise.withResolvers<typeof replied>()
    api.mockReturnValueOnce(response.promise)
    const hidden = vi.spyOn(document, 'hidden', 'get').mockReturnValue(false)
    const view = render(<PrivateDialog {...props} />)
    await user.click(screen.getByRole('button', { name: '시크릿 대화' }))
    await user.click(screen.getByRole('button', { name: '시크릿 대화 시작' }))
    await user.type(await screen.findByRole('textbox'), 'unsent')
    hidden.mockReturnValue(true)
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await waitFor(() => expect(screen.queryByText(/private response/)).toBeNull())
    hidden.mockReturnValue(false)
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'))
    })
    await waitFor(() => expect(api.mock.calls[1][0]).toBe(base + '/' + uid + '/snapshot'))
    expect(screen.queryByRole('textbox')).toBeNull()
    if (revoked) {
      response.reject(new client.ApiError(409, 'MOLDY_PRIVATE_UNAVAILABLE', 'unavailable'))
      expect(await screen.findByText('이 탭에서는 이전 시크릿 대화를 열 수 없어요.')).toBeVisible()
      expect(screen.queryByText(/private response/)).toBeNull()
      expect(sessionStorage.getItem(storageKey)).toBeNull()
    } else {
      response.resolve(replied)
      expect(await screen.findByText(/private response/)).toBeVisible()
      expect(screen.getByRole('textbox')).toHaveValue('unsent')
    }
    expect(api).toHaveBeenCalledTimes(2)
    api.mockResolvedValueOnce(undefined)
    view.unmount()
    if (revoked) expect(api).toHaveBeenCalledTimes(2)
    else {
      expect(api).toHaveBeenCalledTimes(3)
      expect(api.mock.calls[2][0]).toBe(base + '/' + uid)
      expect(api.mock.calls[2][1]).toMatchObject({ method: 'DELETE', keepalive: true })
    }
  },
)
