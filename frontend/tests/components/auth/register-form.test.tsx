import { render, screen, userEvent, waitFor } from '../../test-utils'
import { RegisterForm } from '@/components/auth/RegisterForm'

describe('RegisterForm', () => {
  it('shows a neutral hint first, one linked error on blur and a meter once long enough', async () => {
    render(<RegisterForm onSubmit={vi.fn()} isLoading={false} error={null} />)
    const input = screen.getByLabelText('비밀번호')
    expect(input).toHaveAccessibleDescription('8자 이상 입력해 주세요.')
    expect(input).not.toHaveAttribute('aria-invalid', 'true')
    expect(screen.queryByRole('meter')).not.toBeInTheDocument()
    await userEvent.type(input, 'abc')
    await userEvent.tab()
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(screen.getAllByText('비밀번호는 8자 이상이어야 해요.')).toHaveLength(1)
    expect(input).toHaveAccessibleDescription('비밀번호는 8자 이상이어야 해요.')
    await userEvent.type(input, 'defgh')
    expect(input).not.toHaveAttribute('aria-invalid', 'true')
    expect(screen.getByRole('meter')).toHaveAttribute('aria-valuetext', '약함')
    expect(screen.queryByText('비밀번호는 8자 이상이어야 해요.')).not.toBeInTheDocument()
  })

  it('submits display_name instead of asking for a legal name', async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined)
    render(<RegisterForm onSubmit={onSubmit} isLoading={false} error={null} />)

    await userEvent.type(screen.getByLabelText('표시 이름'), '체스터')
    await userEvent.type(screen.getByLabelText('이메일'), 'chester@example.com')
    await userEvent.type(screen.getByLabelText('비밀번호'), 'correct horse')
    await userEvent.click(screen.getByRole('checkbox'))
    await userEvent.click(screen.getByRole('button', { name: '인증 코드 받기' }))

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith({
        display_name: '체스터',
        email: 'chester@example.com',
        password: 'correct horse',
      })
    })
    expect(screen.getByText('실명을 입력하지 않아도 됩니다.')).toBeInTheDocument()
  })
})
