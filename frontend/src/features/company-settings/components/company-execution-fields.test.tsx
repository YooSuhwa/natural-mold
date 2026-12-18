import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'

import type { CompanyExecutionSettings } from '@/lib/types/tenant-admin'
import { CompanyExecutionFields } from './company-execution-fields'

vi.mock('next-intl', () => ({ useTranslations: () => (key: string) => key }))

it('shows verified approvals by default and preserves an explicit legacy choice', () => {
  const onChange = vi.fn()
  const value: CompanyExecutionSettings = {
    timezone: 'Asia/Seoul',
    registration_policy: null,
    schedules_max_per_user: null,
    runtime: { artifact_write: 'disabled', todo: 'enabled' },
  }
  const view = render(<CompanyExecutionFields value={value} onChange={onChange} readOnly={false} />)
  const select = screen.getByRole('combobox', { name: 'skills' })
  expect(select).toHaveValue('verified')
  expect(screen.getByText('verifiedHint')).toBeVisible()
  fireEvent.change(select, { target: { value: 'legacy' } })
  const legacy = { ...value, runtime: { ...value.runtime, skill_approvals: 'legacy' as const } }
  expect(onChange).toHaveBeenCalledWith(legacy)
  view.rerender(<CompanyExecutionFields value={legacy} onChange={onChange} readOnly />)
  expect(select).toHaveValue('legacy')
  expect(select).toBeDisabled()
  expect(screen.getByText('legacyHint')).toBeVisible()
})
