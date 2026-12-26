import { NextIntlClientProvider } from 'next-intl'
import { toast } from 'sonner'
import english from '../../../../messages/en.json'
import { fireEvent, waitFor } from '@testing-library/react'
import { render, screen } from '../../../../tests/test-utils'
import { describe, expect, it, vi } from 'vitest'

import { notificationText } from '@/components/notifications/notification-text'
import type { NotificationView } from '@/lib/types/notification'
import { CredentialExpiryEditor } from '../credential-expiry-field'

vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn() } }))

describe('credential expiration', () => {
  it('keeps the chosen date after a failed save and allows another try in English', async () => {
    const pending = Promise.withResolvers<void>()
    const save = vi.fn().mockReturnValueOnce(pending.promise).mockResolvedValueOnce(undefined)
    render(
      <NextIntlClientProvider locale="en" messages={english}>
        <CredentialExpiryEditor expiresOn="2035-02-14" save={save} />
      </NextIntlClientProvider>,
    )
    const input = screen.getByLabelText('Key expiration date (optional)')
    expect(input).toHaveAccessibleDescription(/through the end of this date in UTC/)
    fireEvent.change(input, { target: { value: '2036-02-29' } })
    const submit = screen.getByRole('button', { name: 'Save expiration date' })
    fireEvent.click(submit)
    expect(input).toBeDisabled()
    expect(submit).toBeDisabled()
    pending.reject(new Error('unavailable'))
    await waitFor(() =>
      expect(toast.error).toHaveBeenCalledWith('Could not save the expiration date'),
    )
    expect(input).toHaveValue('2036-02-29')
    expect(submit).toBeEnabled()
    fireEvent.click(submit)
    await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Key expiration date saved'))
    expect(save).toHaveBeenLastCalledWith('2036-02-29')
  })

  it('saves an optional calendar day without converting it into a timestamp', async () => {
    const save = vi.fn().mockResolvedValue(undefined)
    render(<CredentialExpiryEditor save={save} />)
    const input = screen.getByLabelText('키 만료일(선택)')
    expect(input).toHaveValue('')
    expect(screen.queryByText('만료일 저장')).toBeNull()
    fireEvent.change(input, { target: { value: '2035-02-15' } })
    fireEvent.click(screen.getByRole('button', { name: '만료일 저장' }))
    await waitFor(() => expect(save).toHaveBeenCalledWith('2035-02-15'))
  })

  it('explicitly clears a saved date without replacing the secret', async () => {
    const save = vi.fn().mockResolvedValue(undefined)
    render(<CredentialExpiryEditor expiresOn="2035-03-15" save={save} />)
    fireEvent.click(screen.getByRole('button', { name: '날짜 지우기' }))
    fireEvent.click(screen.getByRole('button', { name: '만료일 저장' }))
    await waitFor(() => expect(save).toHaveBeenCalledWith(null))
  })

  it('keeps the date read-only when management permission is missing', () => {
    render(<CredentialExpiryEditor expiresOn="2035-03-15" />)
    expect(screen.getByText(/2035-03-15/)).toBeVisible()
    expect(screen.queryByRole('button')).toBeNull()
  })

  it('explains an expiry separately from reconnection and hides a revoked target', () => {
    const item: NotificationView = {
      id: 'expiry',
      kind: 'connection.owner_needed',
      org_id: 'org',
      target: { type: 'credential_expiry', id: 'credential', name: 'Example', accessible: true },
      actor: null,
      payload: { expires_on: '2035-03-15' },
      link: '/credentials',
      read_at: null,
      created_at: '2035-03-01',
    }
    const translate = (key: string, values?: Record<string, string>) =>
      [key, values?.target, values?.date].join(' ').trim()
    expect(notificationText(item, translate)).toBe('kinds.credentialExpiry Example 2035-03-15')
    item.target = { type: 'credential_expiry', id: null, name: null, accessible: false }
    expect(notificationText(item, translate)).toBe('kinds.credentialUnavailable')
  })
})
