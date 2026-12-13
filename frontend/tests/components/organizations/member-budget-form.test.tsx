import { fireEvent } from '@testing-library/react'
import { MemberBudgetForm } from '@/features/organizations/components/member-budget-form'
import { ApiError } from '@/lib/api/errors'
import { render, screen, userEvent, waitFor } from '../../test-utils'
import { makeLimitView } from './org-admin-mocks'

const view = {
  ...makeLimitView(),
  version: 'first',
  weekly_spend_limit: '20',
  monthly_spend_limit: '50',
  weekly_limits_writable: true,
  member_defaults: { week: '15', month: null },
}

it('preserves exact decimal input and saves both changes in one request', async () => {
  const save = vi.fn().mockResolvedValue(undefined)
  render(<MemberBudgetForm view={view} editable pending={false} refresh={vi.fn()} save={save} />)
  fireEvent.change(screen.getByLabelText('개인 주간 한도 금액(USD)'), {
    target: { value: '123456789012.12345678' },
  })
  fireEvent.change(screen.getByLabelText('개인 월간 한도 금액(USD)'), {
    target: { value: '0.00000001' },
  })
  expect(screen.getByRole('status')).toHaveTextContent('주간 한도가 월간 한도보다')
  await userEvent.click(screen.getByRole('button', { name: '저장' }))
  expect(save).toHaveBeenCalledExactlyOnceWith(
    { week: '123456789012.12345678', month: '0.00000001' },
    'first',
  )
})

it('previews inheritance, preserves zero, and allows clearing a locked weekly field', async () => {
  const save = vi.fn().mockResolvedValue(undefined)
  render(
    <MemberBudgetForm
      view={{
        ...view,
        weekly_limits_writable: false,
        member_defaults: { week: '0E-8', month: null },
      }}
      editable
      pending={false}
      save={save}
      refresh={vi.fn()}
    />,
  )
  expect(screen.getByLabelText('개인 주간 한도 금액(USD)')).toHaveAttribute('readonly')
  await userEvent.click(screen.getByRole('checkbox', { name: '개인 주간 한도' }))
  expect(screen.getByText('조직 기본값 따름 · $0')).toBeVisible()
  await userEvent.click(screen.getByRole('button', { name: '저장' }))
  expect(save).toHaveBeenCalledExactlyOnceWith({ week: null }, 'first')
})

it('uses the effective member-default cap and rejects empty and out-of-range edits', async () => {
  const save = vi.fn()
  render(
    <MemberBudgetForm
      defaults
      view={{ ...view, member_default_cap: '20', default_member_limit: '10' }}
      editable
      pending={false}
      refresh={vi.fn()}
      save={save}
    />,
  )
  expect(screen.getByText('상위 월간 한도 $20')).toBeVisible()
  const input = screen.getByLabelText('구성원 기본 월간 한도 금액(USD)')
  for (const value of ['', '-1', '20.00000001', '0.123456789']) {
    fireEvent.change(input, { target: { value } })
    expect(screen.getByRole('button', { name: '기본 한도 저장' })).toBeDisabled()
  }
  fireEvent.change(input, { target: { value: '20' } })
  await userEvent.click(screen.getByRole('button', { name: '기본 한도 저장' }))
  expect(save).toHaveBeenCalledExactlyOnceWith({ month: '20' }, 'first')
})

it('keeps the draft after a concurrent save and requires review of the newer policy', async () => {
  const save = vi
    .fn()
    .mockRejectedValueOnce(new ApiError(409, 'stale_version', 'stale'))
    .mockResolvedValue(undefined)
  const refresh = vi.fn()
  const form = (policy: typeof view) => (
    <MemberBudgetForm view={policy} editable pending={false} refresh={refresh} save={save} />
  )
  const ui = render(form(view))
  fireEvent.change(screen.getByLabelText('개인 주간 한도 금액(USD)'), { target: { value: '18' } })
  await userEvent.click(screen.getByRole('button', { name: '저장' }))
  await waitFor(() => expect(refresh).toHaveBeenCalledOnce())
  ui.rerender(
    form({ ...view, weekly_spend_limit: '17', monthly_spend_limit: '45', version: 'second' }),
  )
  expect(screen.getByRole('alert')).toHaveTextContent('주간 $17, 월간 $45')
  expect(screen.getByLabelText('개인 주간 한도 금액(USD)')).toHaveValue('18')
  expect(screen.getByRole('button', { name: '저장' })).toBeDisabled()
  await userEvent.click(screen.getByRole('button', { name: '현재 값 확인' }))
  expect(screen.getByLabelText('개인 월간 한도 금액(USD)')).toHaveValue('45')
  await userEvent.click(screen.getByRole('button', { name: '저장' }))
  expect(save).toHaveBeenLastCalledWith({ week: '18' }, 'second')
})
