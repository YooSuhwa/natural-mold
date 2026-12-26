import { fireEvent } from '@testing-library/react'
import { http, HttpResponse } from 'msw'
import { expect, it, vi } from 'vitest'

import { server } from '../../../../tests/setup'
import { render, screen, userEvent, waitFor } from '../../../../tests/test-utils'
import { CredentialCreateModal } from '../credential-create-modal'

const key = {
  key: 'http_api_key',
  display_name: '재고 확인',
  category: 'http',
  extends: [],
  properties: [{ name: 'api_key', display_name: 'API Key', kind: 'password', required: true }],
  has_test: false,
  has_oauth: false,
}

function open(mode: 'user' | 'system') {
  const created = vi.fn()
  const requests: unknown[] = []
  const endpoint = mode === 'system' ? 'system-credentials' : 'credentials'
  server.use(
    http.get('*/api/credential-types', () =>
      HttpResponse.json([
        key,
        { ...key, key: 'mcp_oauth2', display_name: '일정 조회', properties: [], has_oauth: true },
      ]),
    ),
    http.post('*/api/' + endpoint, async ({ request }) => {
      requests.push(await request.json())
      return HttpResponse.json({ id: 'saved' }, { status: 201 })
    }),
  )
  render(<CredentialCreateModal open mode={mode} onOpenChange={vi.fn()} onCreated={created} />)
  return { created, requests }
}

it.each(['user', 'system'] as const)(
  'sends the exact end date only when chosen (%s)',
  async (mode) => {
    const { requests, created } = open(mode)
    await userEvent.click(await screen.findByText('재고 확인'))
    const date = screen.getByLabelText('키 만료일(선택)')
    expect(date).toHaveValue('')
    fireEvent.change(date, { target: { value: '2036-02-29' } })
    fireEvent.change(screen.getByLabelText(/API Key/), { target: { value: 'fixture-key' } })
    await userEvent.click(screen.getByRole('button', { name: '자격증명 저장' }))
    await waitFor(() => expect(created).toHaveBeenCalledWith('saved', expect.anything()))
    expect(requests).toContainEqual({
      definition_key: 'http_api_key',
      name: '재고 확인',
      is_shared: false,
      data: { api_key: 'fixture-key' },
      expires_on: '2036-02-29',
    })
  },
)

it.each(['재고 확인', '일정 조회'])(
  'drops the previous date when choosing another definition (%s)',
  async (choice) => {
    const { requests, created } = open('user')
    await userEvent.click(await screen.findByText('재고 확인'))
    fireEvent.change(screen.getByLabelText('키 만료일(선택)'), { target: { value: '2035-04-13' } })
    await userEvent.click(screen.getByRole('button', { name: '뒤로' }))
    await userEvent.click(screen.getByText(choice))
    if (choice === '재고 확인') {
      expect(screen.getByLabelText('키 만료일(선택)')).toHaveValue('')
      fireEvent.change(screen.getByLabelText(/API Key/), { target: { value: 'fixture-key' } })
    } else {
      expect(screen.queryByLabelText('키 만료일(선택)')).not.toBeInTheDocument()
    }
    await userEvent.click(screen.getByRole('button', { name: '자격증명 저장' }))
    await waitFor(() => expect(created).toHaveBeenCalledWith('saved', expect.anything()))
    expect(requests).toContainEqual({
      definition_key: choice === '재고 확인' ? 'http_api_key' : 'mcp_oauth2',
      name: choice,
      is_shared: false,
      data: choice === '재고 확인' ? { api_key: 'fixture-key' } : {},
    })
  },
)
